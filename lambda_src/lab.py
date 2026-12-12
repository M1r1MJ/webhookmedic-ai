"""Consultorio de pruebas: los botones de la página que provocan fallas a propósito.

POST /simulate     {"scenario": "missing_rfc", "count": 1..5}
                   invoca la tienda simulada (StoreFn), que firma y manda los pedidos al webhook.
GET  /erp-mode     modo actual del ERP simulado.
PUT  /erp-mode     {"mode": "schema_v2", "failure_rate": 0.3}  cambia el modo del ERP simulado.
                   Todo modo distinto de "ok" vence a los 10 minutos (expires_at): el ERP vuelve
                   solo a "ok" aunque nadie lo regrese.

Va en una función aparte de ApiFn para que solo esta pueda invocar la tienda y escribir
la configuración del ERP (IAM acotado a esos dos recursos). Todo es sintético.
"""
import json
import os
import time

import common
import erp

STORE_FUNCTION = os.environ.get("STORE_FUNCTION", "")
ERP_CONFIG_PARAM = os.environ.get("ERP_CONFIG_PARAM", "/webhookmedic/erp-config")
MAX_COUNT = 5
SCENARIOS = {"ok", "bad_payload", "missing_rfc", "bad_signature", "tampered",
             "expired_timestamp", "missing_signature"}
ERP_MODES = {"ok", "random", "schema_v2", "timeout",
             "http_500", "http_503", "http_429", "http_401", "http_409"}
DEFAULT_FAILURE_RATE = 0.3
MODE_TTL_S = int(os.environ.get("ERP_MODE_TTL_S", "600"))  # 10 minutos


def _json_body(event: dict):
    raw = event.get("body") or ""
    if len(raw.encode("utf-8")) > 2048:
        return None, common.http(413, {"error": "body too large"})
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None, common.http(400, {"error": "body must be JSON"})
    if not isinstance(data, dict):
        return None, common.http(400, {"error": "body must be a JSON object"})
    return data, None


def simulate(event: dict) -> dict:
    data, err = _json_body(event)
    if err:
        return err
    scenario = data.get("scenario", "ok")
    if scenario not in SCENARIOS:
        return common.http(400, {"error": f"scenario must be one of {sorted(SCENARIOS)}"})
    try:
        count = int(data.get("count", 1))
    except (TypeError, ValueError):
        return common.http(400, {"error": "count must be an integer"})
    if not 1 <= count <= MAX_COUNT:
        return common.http(400, {"error": f"count must be between 1 and {MAX_COUNT}"})

    resp = common.client("lambda").invoke(
        FunctionName=STORE_FUNCTION,
        InvocationType="RequestResponse",
        Payload=json.dumps({"scenario": scenario, "count": count}).encode(),
    )
    payload = json.loads(resp["Payload"].read() or b"{}")
    if resp.get("FunctionError") or "results" not in payload:
        common.log("error", "store simulation failed", error=str(payload)[:300])
        return common.http(502, {"error": "store simulation failed"})
    common.log("info", "simulation sent", scenario=scenario, count=count)
    return common.http(200, payload)


def _read_mode() -> dict:
    raw = common.client("ssm").get_parameter(Name=ERP_CONFIG_PARAM)["Parameter"]["Value"]
    try:
        cfg = json.loads(raw)
    except json.JSONDecodeError:
        cfg = {}
    mode = erp.effective_mode(cfg)  # misma regla que el ERP: si venció, es "ok"
    out = {"mode": mode, "failure_rate": cfg.get("failure_rate", DEFAULT_FAILURE_RATE)}
    if mode != "ok" and cfg.get("expires_at") is not None:
        out["expires_at"] = cfg["expires_at"]
    return out


def get_erp_mode(event: dict) -> dict:
    return common.http(200, _read_mode())


def put_erp_mode(event: dict) -> dict:
    data, err = _json_body(event)
    if err:
        return err
    mode = data.get("mode")
    if mode not in ERP_MODES:
        return common.http(400, {"error": f"mode must be one of {sorted(ERP_MODES)}"})
    try:
        rate = float(data.get("failure_rate", DEFAULT_FAILURE_RATE))
    except (TypeError, ValueError):
        return common.http(400, {"error": "failure_rate must be a number"})
    if not 0 <= rate <= 1:
        return common.http(400, {"error": "failure_rate must be between 0 and 1"})

    cfg = {"mode": mode, "failure_rate": rate}
    if mode != "ok":
        cfg["expires_at"] = int(time.time()) + MODE_TTL_S
    common.client("ssm").put_parameter(Name=ERP_CONFIG_PARAM, Value=json.dumps(cfg),
                                       Type="String", Overwrite=True)
    common.log("info", "erp mode changed", **cfg)
    return common.http(200, cfg)


ROUTES = {
    ("POST", "/simulate"): simulate,
    ("GET", "/erp-mode"): get_erp_mode,
    ("PUT", "/erp-mode"): put_erp_mode,
}


def handler(event, context):
    fn = ROUTES.get((event.get("httpMethod"), event.get("resource")))
    if not fn:
        return common.http(404, {"error": "route not found"})
    return fn(event)
