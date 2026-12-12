"""Tienda simulada: genera pedidos, los firma con HMAC y los manda a POST /webhook/tienda.

Se invoca directamente (no está expuesta en la API):

  aws lambda invoke --function-name <StoreFunctionName> \
      --cli-binary-format raw-in-base64-out \
      --payload '{"count": 3, "scenario": "ok"}' out.json

Escenarios:
  ok                  pedido válido y bien firmado
  bad_payload         firma válida, pero el pedido trae un total incorrecto y sin email -> ERP 422
  missing_rfc         pedido válido sin customer.rfc (falla solo con el ERP en modo schema_v2)
  bad_signature       firmado con otro secreto                       -> firma_invalida
  tampered            el body se modifica después de firmar          -> firma_invalida
  expired_timestamp   timestamp de hace 1 hora                       -> firma_invalida
  missing_signature   sin header X-Signature                         -> firma_invalida
"""
import json
import os
import random
import time
import urllib.error
import urllib.request
import uuid

import common

API_URL = os.environ.get("API_URL", "").rstrip("/")
SOURCE = "tienda"
MAX_COUNT = 20
SCENARIOS = {"ok", "bad_payload", "missing_rfc", "bad_signature", "tampered",
             "expired_timestamp", "missing_signature"}
CATALOG = [("SKU-CAFE-500", 189.0), ("SKU-TAZA-01", 149.5), ("SKU-FILTRO-100", 59.9),
           ("SKU-MOLINO-X", 1299.0)]


def make_order(scenario: str) -> dict:
    items = []
    for sku, price in random.sample(CATALOG, k=random.randint(1, 3)):
        items.append({"sku": sku, "qty": random.randint(1, 3), "price": price})
    total = round(sum(i["qty"] * i["price"] for i in items), 2)
    n = random.randint(1000, 9999)
    order = {
        "order_id": f"ORD-{uuid.uuid4().hex[:8].upper()}",
        "created_at": int(time.time()),
        "customer": {"name": f"Cliente {n}", "email": f"cliente{n}@ejemplo.com",
                     "rfc": f"XAXX01010{n % 10}000"},
        "items": items,
        "currency": "MXN",
        "total": total,
    }
    if scenario == "bad_payload":
        order["total"] = round(total * 0.9, 2)
        del order["customer"]["email"]
    if scenario == "missing_rfc":
        del order["customer"]["rfc"]
    return order


def send(order: dict, scenario: str) -> dict:
    body = json.dumps(order, ensure_ascii=False, separators=(",", ":"))
    ts = str(int(time.time()) - (3600 if scenario == "expired_timestamp" else 0))
    secret = b"secreto-equivocado" if scenario == "bad_signature" else common.get_hmac_secret()
    headers = {"Content-Type": "application/json", "X-Timestamp": ts,
               "X-Signature": common.sign(secret, ts, body), "User-Agent": "tienda-simulada/1.0"}
    if scenario == "missing_signature":
        headers.pop("X-Signature")
    if scenario == "tampered":
        body = body.replace('"currency":"MXN"', '"currency":"USD"')

    req = urllib.request.Request(f"{API_URL}/webhook/{SOURCE}", data=body.encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - URL fija del stack
            return {"http": resp.status, "response": json.loads(resp.read() or b"{}")}
    except urllib.error.HTTPError as err:
        return {"http": err.code, "response": json.loads(err.read() or b"{}")}


def handler(event, context):
    event = event or {}
    scenario = event.get("scenario", "ok")
    if scenario not in SCENARIOS:
        return {"error": f"scenario must be one of {sorted(SCENARIOS)}"}
    count = max(1, min(int(event.get("count", 1)), MAX_COUNT))
    results = []
    for _ in range(count):
        order = make_order(scenario)
        results.append({"order_id": order["order_id"], "scenario": scenario, **send(order, scenario)})
    return {"sent": len(results), "results": results}
