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

SYSTEM_PROMPT = """Eres WebhookMedic, experto en integraciones por webhooks entre una tienda en línea y un ERP.
Recibes un diagnóstico preliminar hecho por reglas, la respuesta del ERP y la estructura del pedido.
Explica la falla en español claro para alguien no técnico y propone cómo corregirla.

Reglas:
- Responde SOLO con un objeto JSON válido, sin texto adicional ni bloques de código.
- Valores como [EMAIL], [TELEFONO], [RFC] están ocultos a propósito; no los pidas ni los inventes.
- "suggested_patch" describe cambios genéricos al pedido (aplican a cualquier pedido con esta falla), o [] si no aplica.

Esquema:
{
  "plain_explanation": "2-3 frases sencillas",
  "probable_cause": "causa técnica en una frase",
  "fix_steps": ["paso 1", "paso 2"],
  "suggested_patch": [{"op": "add|replace|remove", "path": "/campo/subcampo", "value_hint": "qué valor poner"}],
  "retry_will_help": true
}"""


def cache_key(source: str, rule: dict, status_code, erp_body: dict | None) -> str:
    erp_body = erp_body or {}
    shape = {
        "source": source,
        "rule": rule.get("rule"),
        "status": status_code,
        "erp_error": erp_body.get("error"),
        "erp_fields": sorted(map(str, erp_body.get("fields") or [])),
        "model": MODEL_ID,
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
        "diagnostico_reglas": rule,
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
    except Exception as exc:  # noqa: BLE001 - si Nova falla nos quedamos con las reglas
        common.log("warn", "nova enrich failed", error=repr(exc))
        return {"ai": None, "cache_hit": False, "error": type(exc).__name__}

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
