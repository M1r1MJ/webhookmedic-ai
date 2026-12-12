"""ERP simulado. Responde como un servicio HTTP: {"statusCode": int, "body": dict}.

Valida siempre el pedido y luego aplica el modo de falla leído de SSM
(/webhookmedic/erp-config, JSON). Para cambiarlo:

  aws ssm put-parameter --name /webhookmedic/erp-config --overwrite --type String \
      --value '{"mode":"random","failure_rate":0.4}'

Modos:
  ok          sin fallas (solo validación)
  random      falla con probabilidad failure_rate eligiendo entre 500, 503, 429 y timeout
  http_500 | http_503 | http_429 | http_401 | http_409   siempre responde ese código
  timeout     tarda más que el timeout del worker
  schema_v2   el ERP "cambió su contrato": exige customer.rfc (falla 422 si no viene)

Vencimiento: si la configuración trae "expires_at" (epoch en segundos) y ya pasó, el ERP
se comporta como "ok". Así un modo de falla puesto desde la demo no se queda activo para siempre,
sin que el ERP necesite permiso de escritura.
"""
import json
import os
import random
import time
import uuid

import common

CONFIG_PARAM = os.environ.get("ERP_CONFIG_PARAM", "/webhookmedic/erp-config")
TIMEOUT_SLEEP_S = int(os.environ.get("TIMEOUT_SLEEP_S", "12"))
CURRENCIES = {"MXN", "USD"}
FIXED = {"http_500": 500, "http_503": 503, "http_429": 429, "http_401": 401, "http_409": 409}
ERRORS = {500: "internal_error", 503: "service_unavailable", 429: "too_many_requests",
          401: "invalid_credentials", 409: "duplicate_order"}

_cfg = {"value": None, "at": 0.0}


def get_config() -> dict:
    if _cfg["value"] is None or time.time() - _cfg["at"] > 10:
        try:
            raw = common.client("ssm").get_parameter(Name=CONFIG_PARAM)["Parameter"]["Value"]
            _cfg["value"] = json.loads(raw)
        except Exception as exc:  # noqa: BLE001 - config inválida = modo ok
            common.log("warn", "erp config unreadable, using ok", error=repr(exc))
            _cfg["value"] = {"mode": "ok"}
        _cfg["at"] = time.time()
    return _cfg["value"]


def _absent(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def validate(order, require_rfc: bool = False) -> dict:
    """Devuelve {"missing": [...], "invalid": [...]} separando campos ausentes de campos con valor incorrecto."""
    missing, invalid = [], []

    def check(path, value, ok):
        if _absent(value):
            missing.append(path)
        elif not ok(value):
            invalid.append(path)

    if not isinstance(order, dict):
        return {"missing": [], "invalid": ["order (debe ser objeto)"]}

    check("order_id", order.get("order_id"), lambda v: isinstance(v, str))
    customer = order.get("customer")
    if _absent(customer):
        missing.append("customer")
    elif not isinstance(customer, dict):
        invalid.append("customer")
    else:
        check("customer.email", customer.get("email"), lambda v: isinstance(v, str) and "@" in v)
        if require_rfc:
            check("customer.rfc", customer.get("rfc"), lambda v: isinstance(v, str) and len(v) in (12, 13))
    check("currency", order.get("currency"), lambda v: v in CURRENCIES)

    items = order.get("items")
    if _absent(items):
        missing.append("items")
    elif not isinstance(items, list):
        invalid.append("items")
    else:
        computed, items_ok = 0.0, True
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                invalid.append(f"items[{i}]")
                items_ok = False
                continue
            before = len(missing) + len(invalid)
            check(f"items[{i}].sku", it.get("sku"), lambda v: isinstance(v, str))
            check(f"items[{i}].qty", it.get("qty"), lambda v: isinstance(v, int) and v > 0)
            check(f"items[{i}].price", it.get("price"),
                  lambda v: isinstance(v, (int, float)) and v >= 0)
            if len(missing) + len(invalid) > before:
                items_ok = False
            else:
                computed += it["qty"] * it["price"]
        total = order.get("total")
        if _absent(total):
            missing.append("total")
        elif not isinstance(total, (int, float)):
            invalid.append("total")
        elif items_ok and abs(total - computed) > 0.01:
            invalid.append("total")
    return {"missing": missing, "invalid": invalid}


def effective_mode(cfg: dict, now: float | None = None) -> str:
    """Modo vigente: si el modo de falla ya venció, el ERP vuelve a 'ok'."""
    expires_at = cfg.get("expires_at")
    if expires_at is not None:
        try:
            if (now if now is not None else time.time()) >= float(expires_at):
                return "ok"
        except (TypeError, ValueError):
            return "ok"  # vencimiento ilegible: lo seguro es no fallar a propósito
    return cfg.get("mode", "ok")


def handler(event, context):
    cfg = get_config()
    mode = effective_mode(cfg)

    if mode == "timeout":
        time.sleep(TIMEOUT_SLEEP_S)
    if mode == "random" and random.random() < float(cfg.get("failure_rate", 0.3)):
        choice = random.choice([500, 503, 429, "timeout"])
        if choice == "timeout":
            time.sleep(TIMEOUT_SLEEP_S)
        else:
            return {"statusCode": choice, "body": {"error": ERRORS[choice]}}
    if mode in FIXED:
        code = FIXED[mode]
        return {"statusCode": code, "body": {"error": ERRORS[code]}}

    result = validate(event.get("order"), require_rfc=(mode == "schema_v2"))
    if result["missing"] or result["invalid"]:
        return {"statusCode": 422, "body": {
            "error": "validation_error",
            "missing": result["missing"],      # campos ausentes
            "invalid": result["invalid"],      # campos presentes con valor incorrecto
            "fields": result["missing"] + result["invalid"],  # compatibilidad
        }}

    return {"statusCode": 201, "body": {"erp_id": f"ERP-{uuid.uuid4().hex[:10].upper()}",
                                        "order_id": event["order"]["order_id"]}}
