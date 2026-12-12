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


def validate(order, require_rfc: bool = False) -> list[str]:
    if not isinstance(order, dict):
        return ["order (debe ser objeto)"]
    bad = []
    if not isinstance(order.get("order_id"), str) or not order.get("order_id"):
        bad.append("order_id")
    customer = order.get("customer")
    if not isinstance(customer, dict) or "@" not in str(customer.get("email", "")):
        bad.append("customer.email")
    if require_rfc and (not isinstance(customer, dict) or not customer.get("rfc")):
        bad.append("customer.rfc")
    if order.get("currency") not in CURRENCIES:
        bad.append("currency")
    items = order.get("items")
    if not isinstance(items, list) or not items:
        bad.append("items")
        return bad
    computed = 0.0
    for i, it in enumerate(items):
        if not isinstance(it, dict) or not it.get("sku"):
            bad.append(f"items[{i}].sku")
            continue
        qty, price = it.get("qty"), it.get("price")
        if not isinstance(qty, int) or qty <= 0:
            bad.append(f"items[{i}].qty")
        if not isinstance(price, (int, float)) or price < 0:
            bad.append(f"items[{i}].price")
        if not bad:
            computed += qty * price
    total = order.get("total")
    if not isinstance(total, (int, float)):
        bad.append("total")
    elif not bad and abs(total - computed) > 0.01:
        bad.append("total (no coincide con la suma de items)")
    return bad


def handler(event, context):
    cfg = get_config()
    mode = cfg.get("mode", "ok")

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

    bad = validate(event.get("order"), require_rfc=(mode == "schema_v2"))
    if bad:
        return {"statusCode": 422, "body": {"error": "validation_error", "fields": bad}}

    return {"statusCode": 201, "body": {"erp_id": f"ERP-{uuid.uuid4().hex[:10].upper()}",
                                        "order_id": event["order"]["order_id"]}}
