"""Worker: consume la cola SQS y entrega cada evento al ERP simulado.

- 2xx                -> entregado
- falla reintentable -> reintentando (backoff con ChangeMessageVisibility); tras MAX_RECEIVES pasa a la DLQ -> en_dlq
- falla permanente   -> fallido (no se reintenta; se corrige y se usa /events/{id}/replay)

En cada falla: diagnóstico por reglas y luego Nova Lite (con caché en DynamoDB).
"""
import json
import os

from botocore.config import Config
from botocore.exceptions import ReadTimeoutError

import common
import nova
import rules

ERP_FUNCTION = os.environ.get("ERP_FUNCTION", "")
ERP_TIMEOUT_S = int(os.environ.get("ERP_TIMEOUT_S", "8"))
MAX_RECEIVES = int(os.environ.get("MAX_RECEIVES", "3"))
BACKOFF_S = [10, 30, 60]

_lambda = None


def _erp_client():
    global _lambda
    if _lambda is None:
        import boto3
        _lambda = boto3.client("lambda", config=Config(
            read_timeout=ERP_TIMEOUT_S, connect_timeout=3, retries={"max_attempts": 0}))
    return _lambda


def call_erp(event_id: str, source: str, order: dict) -> tuple[int | None, dict | None, str | None]:
    """Devuelve (status_code, body, error). Simula una llamada HTTP al ERP."""
    try:
        resp = _erp_client().invoke(
            FunctionName=ERP_FUNCTION,
            Payload=json.dumps({"event_id": event_id, "source": source, "order": order}).encode(),
        )
    except ReadTimeoutError:
        return None, None, "timeout"
    except Exception as exc:  # noqa: BLE001
        return None, None, type(exc).__name__
    payload = json.loads(resp["Payload"].read() or b"{}")
    if resp.get("FunctionError"):
        return 500, {"error": "erp_crashed", "detail": payload.get("errorType")}, None
    return int(payload.get("statusCode", 500)), payload.get("body"), None


def _update(event_id: str, status: str, detail: str, extra: dict | None = None):
    names = {"#s": "status"}
    values = {":s": status, ":now": common.now_ms(),
              ":h": [{"ts": common.now_ms(), "status": status, "detail": detail[:300]}]}
    expr = "SET #s = :s, updated_at = :now, history = list_append(history, :h)"
    for i, (k, v) in enumerate((extra or {}).items()):
        names[f"#e{i}"] = k
        values[f":e{i}"] = v
        expr += f", #e{i} = :e{i}"
    common.table(common.EVENTS_TABLE).update_item(
        Key={"id": event_id}, UpdateExpression=expr,
        ExpressionAttributeNames=names, ExpressionAttributeValues=values,
    )


def process(record: dict) -> bool:
    """Procesa un mensaje. Devuelve True si debe reintentarse (falla en el batch)."""
    event_id = json.loads(record["body"])["event_id"]
    receive_count = int(record["attributes"].get("ApproximateReceiveCount", "1"))
    item = common.table(common.EVENTS_TABLE).get_item(Key={"id": event_id}).get("Item")
    if not item or item["status"] not in ("en_cola", "reintentando"):
        common.log("info", "skip event", id=event_id, status=item and item["status"])
        return False

    attempts = int(item.get("attempts", 0)) + 1
    try:
        order = json.loads(item["body"])
        status_code, erp_body, error = call_erp(event_id, item["source"], order)
    except json.JSONDecodeError:
        order, status_code, erp_body, error = item["body"][:2000], None, None, "payload_no_json"

    if error is None and status_code is not None and 200 <= status_code < 300:
        _update(event_id, "entregado", f"ERP HTTP {status_code}",
                {"attempts": attempts, "erp_response": common.dumps(erp_body)})
        common.log("info", "delivered", id=event_id, attempts=attempts)
        return False

    # --- Falla: reglas primero, luego Nova Lite (cacheado) ---
    rule = rules.diagnose_delivery(status_code, error, erp_body)
    ai = nova.enrich(item["source"], rule, status_code, erp_body, order)
    diagnosis = {"rules": rule, "ai": ai["ai"], "ai_cache_hit": ai["cache_hit"], "ai_error": ai["error"]}
    last_error = {"status_code": status_code, "error": error, "erp_body": erp_body, "attempt": attempts}

    retry = rule["retryable"]
    if retry and receive_count >= MAX_RECEIVES:
        new_status, retry_batch = "en_dlq", True  # devolverlo hace que SQS lo mande a la DLQ
    elif retry:
        new_status, retry_batch = "reintentando", True
    else:
        new_status, retry_batch = "fallido", False

    _update(event_id, new_status, f"{rule['rule']} (HTTP {status_code}, {error})", {
        "attempts": attempts,
        "last_error": common.dumps(last_error),
        "diagnosis": common.dumps(diagnosis),
        "diagnosis_category": rule["category"],
    })

    if retry_batch:
        delay = 0 if new_status == "en_dlq" else BACKOFF_S[min(receive_count - 1, len(BACKOFF_S) - 1)]
        common.client("sqs").change_message_visibility(
            QueueUrl=common.QUEUE_URL, ReceiptHandle=record["receiptHandle"], VisibilityTimeout=delay)
    common.log("warn", "delivery failed", id=event_id, status=new_status, rule=rule["rule"],
               attempts=attempts, ai_cache_hit=ai["cache_hit"])
    return retry_batch


def handler(event, context):
    failures = []
    for record in event.get("Records", []):
        try:
            if process(record):
                failures.append({"itemIdentifier": record["messageId"]})
        except Exception as exc:  # noqa: BLE001 - error inesperado: reintenta solo ese mensaje
            common.log("error", "worker error", messageId=record.get("messageId"), error=repr(exc))
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
