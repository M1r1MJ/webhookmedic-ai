"""Enriquecimiento del diagnóstico con Amazon Nova Lite, con caché en DynamoDB.

La clave de caché depende solo de la *forma* del error (origen, regla, código HTTP,
código y campos de error del ERP), no de los datos del pedido: el mismo tipo de
falla repetida no vuelve a llamar al modelo.
"""
import hashlib
import json
import os
import re

from botocore.config import Config

import common

MODEL_ID = os.environ.get("MODEL_ID", "amazon.nova-lite-v1:0")
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS", "700"))
CACHE_TTL_DAYS = int(os.environ.get("CACHE_TTL_DAYS", "7"))
NOVA_ENABLED = os.environ.get("NOVA_ENABLED", "true").lower() == "true"

# Subir esta versión invalida la caché (cambió el prompt o el contrato de la respuesta).
PROMPT_VERSION = "2"

SYSTEM_PROMPT = """Eres WebhookMedic, experto en integraciones por webhooks entre una tienda en línea y un ERP.
Recibes:
- "hechos_confirmados": el diagnóstico de un motor de reglas determinista. Es la VERDAD de partida.
- "respuesta_erp" y la estructura del "pedido".
Tu trabajo es explicar esos hechos en español claro para alguien no técnico y proponer cómo corregirlos.

Reglas obligatorias:
- NUNCA contradigas "hechos_confirmados". No cambies la categoría, ni la causa, ni si es reintentable.
- Si un campo está en "missing_fields", el campo FALTA: di "falta el campo ..." (no digas que es inválido
  ni incorrecto) y en "suggested_patch" usa op "add" para ese campo.
- Si un campo está en "invalid_fields", el campo EXISTE pero su valor es incorrecto: usa op "replace".
- Usa exactamente las rutas de "parche_base"; puedes añadir "value_hint", pero no cambies op ni path.
- "retry_will_help" debe ser igual a "retryable" de los hechos.
- Valores como [EMAIL], [TELEFONO], [RFC] están ocultos a propósito; no los pidas ni los inventes.
- Responde SOLO con un objeto JSON válido, sin texto adicional ni bloques de código.

Esquema:
{
  "plain_explanation": "2-3 frases sencillas",
  "probable_cause": "causa técnica en una frase",
  "fix_steps": ["paso 1", "paso 2"],
  "suggested_patch": [{"op": "add|replace|remove", "path": "/campo/subcampo", "value_hint": "qué valor poner"}],
  "retry_will_help": true
}"""

MISSING_WORDS = ("falta", "faltan", "faltante", "no incluye", "no trae", "no viene", "ausente", "sin el campo")
INVALID_WORDS = ("inválid", "invalid", "incorrect", "erróne", "mal formad")


def cache_key(source: str, rule: dict, status_code, erp_body: dict | None) -> str:
    erp_body = erp_body or {}
    shape = {
        "source": source,
        "rule": rule.get("rule"),
        "status": status_code,
        "erp_error": erp_body.get("error"),
        "erp_fields": sorted(map(str, erp_body.get("fields") or [])),
        "erp_missing": sorted(map(str, erp_body.get("missing") or [])),
        "erp_invalid": sorted(map(str, erp_body.get("invalid") or [])),
        "model": MODEL_ID,
        "prompt_version": PROMPT_VERSION,
    }
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()


def _parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("model did not return JSON")
    return json.loads(text[start : end + 1])


def enforce_rules(ai: dict, rule: dict) -> tuple[dict, list[str]]:
    """Garantiza que la respuesta del modelo no contradiga los hechos de las reglas.

    Devuelve (respuesta_corregida, lista_de_correcciones).
    """
    fixes = []
    facts = rule.get("facts") or {}
    missing = facts.get("missing_fields") or []
    base_patch = rule.get("patch") or []

    # 1. Parche: op y path salen de las reglas; del modelo solo tomamos value_hint.
    if base_patch:
        hints = {p.get("path"): p.get("value_hint") for p in ai.get("suggested_patch") or []
                 if isinstance(p, dict)}
        merged = []
        for p in base_patch:
            item = dict(p)
            if hints.get(p["path"]):
                item["value_hint"] = hints[p["path"]]
            merged.append(item)
        if [(p.get("op"), p.get("path")) for p in ai.get("suggested_patch") or [] if isinstance(p, dict)] \
                != [(p["op"], p["path"]) for p in base_patch]:
            fixes.append("suggested_patch")
        ai["suggested_patch"] = merged

    # 2. Reintentable: lo decide la regla.
    if ai.get("retry_will_help") != rule.get("retryable"):
        ai["retry_will_help"] = rule.get("retryable")
        fixes.append("retry_will_help")

    # 3. Campo faltante: la explicación debe decir que falta.
    text = str(ai.get("plain_explanation", "")).lower()
    says_invalid = any(w in text for w in INVALID_WORDS)
    only_missing = missing and not facts.get("invalid_fields")
    if missing and (not any(w in text for w in MISSING_WORDS) or (only_missing and says_invalid)):
        ai["plain_explanation"] = (
            rule["explanation"] + " Agrega " + ", ".join(missing)
            + " al pedido y vuelve a enviarlo con el botón de reenviar (replay)."
        )
        fixes.append("plain_explanation")
    return ai, fixes


def _bedrock():
    return common.client(
        "bedrock-runtime",
        config=Config(retries={"max_attempts": 3, "mode": "adaptive"}, read_timeout=20),
    )


def enrich(source: str, rule: dict, status_code, erp_body: dict | None, order) -> dict:
    """Devuelve {"ai": {...} | None, "cache_hit": bool, "error": str | None}."""
    if not NOVA_ENABLED:
        return {"ai": None, "cache_hit": False, "error": "nova_disabled"}

    key = cache_key(source, rule, status_code, erp_body)
    cache = common.table(common.CACHE_TABLE)
    hit = cache.get_item(Key={"cache_key": key}).get("Item")
    if hit:
        return {"ai": json.loads(hit["response"]), "cache_hit": True, "error": None}

    prompt = {
        "origen": source,
        "hechos_confirmados": {
            "categoria": rule.get("category"),
            "regla": rule.get("rule"),
            "explicacion": rule.get("explanation"),
            "retryable": rule.get("retryable"),
            **(rule.get("facts") or {}),
        },
        "parche_base": rule.get("patch") or [],
        "respuesta_erp": {"status": status_code, "body": erp_body},
        "pedido": common.mask_pii(order),
    }
    try:
        resp = _bedrock().converse(
            modelId=MODEL_ID,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": common.dumps(prompt)}]}],
            inferenceConfig={"maxTokens": MAX_OUTPUT_TOKENS, "temperature": 0.2},
        )
        text = "".join(c.get("text", "") for c in resp["output"]["message"]["content"])
        ai = _parse_json(text)
        if not isinstance(ai, dict):
            raise ValueError("model JSON is not an object")
    except Exception as exc:  # noqa: BLE001 - si Nova falla nos quedamos con las reglas
        common.log("warn", "nova enrich failed", error=repr(exc))
        return {"ai": None, "cache_hit": False, "error": type(exc).__name__}

    ai, fixes = enforce_rules(ai, rule)
    if fixes:
        common.log("warn", "nova contradicted rules, corrected", fixes=fixes)
    ai["rules_enforced"] = fixes
    usage = resp.get("usage", {})
    cache.put_item(Item={
        "cache_key": key,
        "response": common.dumps(ai),
        "model_id": MODEL_ID,
        "input_tokens": int(usage.get("inputTokens", 0)),
        "output_tokens": int(usage.get("outputTokens", 0)),
        "created_at": common.now_ms(),
        "expires_at": common.ttl_epoch(CACHE_TTL_DAYS),
    })
    common.log("info", "nova enrich", cache_key=key, usage=usage)
    return {"ai": ai, "cache_hit": False, "error": None}
