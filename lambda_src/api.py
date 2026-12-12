"""API de WebhookMedic AI.

POST /webhook/{source}        recibe un webhook firmado (HMAC). Sin API key: la firma es la autenticación.
GET  /events                  lista eventos (más recientes primero). Requiere API key.
GET  /events/{id}             detalle con diagnóstico. Requiere API key.
POST /events/{id}/replay      reencola un evento, opcionalmente con body corregido. Requiere API key.

Estados: firma_invalida | en_cola | entregado | reintentando | fallido | en_dlq
"""
import base64
import json
import os
import re
import uuid

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

import common
import rules

MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", "65536"))
SOURCE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
REPLAYABLE = {"fallido", "en_dlq", "firma_invalida"}
STATUSES = {"firma_invalida", "en_cola", "entregado", "reintentando", "fallido", "en_dlq"}


def _history(status: str, detail: str) -> dict:
    return {"ts": common.now_ms(), "status": status, "detail": detail[:300]}


def _enqueue(event_id: str):
    common.client("sqs").send_message(
        QueueUrl=common.QUEUE_URL, MessageBody=json.dumps({"event_id": event_id})
    )


# --------------------------------------------------------------------------- #
# POST /webhook/{source}
# --------------------------------------------------------------------------- #
def receive_webhook(event: dict) -> dict:
    source = (event.get("pathParameters") or {}).get("source", "")
    if not SOURCE_RE.match(source):
        return common.http(400, {"error": "invalid source"})
    if event.get("isBase64Encoded"):
        return common.http(415, {"error": "binary bodies are not supported"})
    body = event.get("body") or ""
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        return common.http(413, {"error": f"body too large (max {MAX_BODY_BYTES} bytes)"})

    headers = common.lower_headers(event)
    reason = common.verify_signature(common.get_hmac_secret(), headers, body)

    now = common.now_ms()
    item = {
        "id": str(uuid.uuid4()),
        "entity": "EVENT",
        "source": source,
        "received_at": now,
        "updated_at": now,
        "expires_at": common.ttl_epoch(),
        "headers": common.redact_headers(headers),
        "body": body,
        "signature_valid": reason is None,
        "attempts": 0,
        "replays": 0,
    }

    if reason:
        diagnosis = rules.diagnose_signature(reason)
        item.update({
            "status": "firma_invalida",
            "signature_error": reason,
            "diagnosis": common.dumps({"rules": diagnosis, "ai": None}),
            "diagnosis_category": diagnosis["category"],
            "history": [_history("firma_invalida", reason)],
        })
        common.table(common.EVENTS_TABLE).put_item(Item=item)
        common.log("warn", "invalid signature", id=item["id"], source=source, reason=reason)
        return common.http(401, {"id": item["id"], "status": "firma_invalida", "reason": reason})

    item.update({"status": "en_cola", "history": [_history("en_cola", "firma valida")]})
    common.table(common.EVENTS_TABLE).put_item(Item=item)
    _enqueue(item["id"])
    common.log("info", "webhook accepted", id=item["id"], source=source)
    return common.http(202, {"id": item["id"], "status": "en_cola"})


# --------------------------------------------------------------------------- #
# GET /events
# --------------------------------------------------------------------------- #
def list_events(event: dict) -> dict:
    qs = event.get("queryStringParameters") or {}
    try:
        limit = max(1, min(int(qs.get("limit", "20")), 50))
    except ValueError:
        return common.http(400, {"error": "limit must be an integer"})

    kwargs = {
        "IndexName": "by_time",
        "KeyConditionExpression": Key("entity").eq("EVENT"),
        "ScanIndexForward": False,
        "Limit": limit,
    }
    status = qs.get("status")
    if status:
        if status not in STATUSES:
            return common.http(400, {"error": f"status must be one of {sorted(STATUSES)}"})
        kwargs["FilterExpression"] = Attr("status").eq(status)
    if qs.get("cursor"):
        try:
            kwargs["ExclusiveStartKey"] = json.loads(base64.urlsafe_b64decode(qs["cursor"]))
        except Exception:  # noqa: BLE001
            return common.http(400, {"error": "invalid cursor"})

    resp = common.table(common.EVENTS_TABLE).query(**kwargs)
    cursor = None
    if resp.get("LastEvaluatedKey"):
        cursor = base64.urlsafe_b64encode(common.dumps(resp["LastEvaluatedKey"]).encode()).decode()
    return common.http(200, {"items": resp.get("Items", []), "next_cursor": cursor})


# --------------------------------------------------------------------------- #
# GET /events/{id}
# --------------------------------------------------------------------------- #
def _get(event_id: str):
    try:
        uuid.UUID(event_id)
    except ValueError:
        return None
    return common.table(common.EVENTS_TABLE).get_item(Key={"id": event_id}).get("Item")


def get_event(event: dict) -> dict:
    item = _get((event.get("pathParameters") or {}).get("id", ""))
    if not item:
        return common.http(404, {"error": "not found"})
    for field in ("diagnosis", "last_error"):
        if isinstance(item.get(field), str):
            item[field] = json.loads(item[field])
    item.pop("entity", None)
    return common.http(200, item)


# --------------------------------------------------------------------------- #
# POST /events/{id}/replay   body opcional: {"body": {...pedido corregido...}}
# --------------------------------------------------------------------------- #
def replay_event(event: dict) -> dict:
    event_id = (event.get("pathParameters") or {}).get("id", "")
    item = _get(event_id)
    if not item:
        return common.http(404, {"error": "not found"})
    if item["status"] not in REPLAYABLE:
        return common.http(409, {"error": f"cannot replay an event in status '{item['status']}'",
                                 "replayable_statuses": sorted(REPLAYABLE)})

    new_body = None
    raw = event.get("body")
    if raw:
        if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
            return common.http(413, {"error": "body too large"})
        try:
            req = json.loads(raw)
        except json.JSONDecodeError:
            return common.http(400, {"error": "replay body must be JSON"})
        if not isinstance(req, dict):
            return common.http(400, {"error": "replay body must be a JSON object"})
        if "body" in req:
            new_body = req["body"] if isinstance(req["body"], str) else common.dumps(req["body"])

    expr = ("SET #s = :s, attempts = :zero, replays = replays + :one, updated_at = :now, "
            "history = list_append(history, :h)")
    values = {":s": "en_cola", ":zero": 0, ":one": 1, ":now": common.now_ms(),
              ":h": [_history("en_cola", "replay" + (" con body corregido" if new_body else ""))],
              ":expected": item["status"]}
    if new_body is not None:
        expr += ", body = :b, original_body = if_not_exists(original_body, :orig)"
        values[":b"] = new_body
        values[":orig"] = item["body"]

    try:
        common.table(common.EVENTS_TABLE).update_item(
            Key={"id": event_id},
            UpdateExpression=expr,
            ConditionExpression="#s = :expected",  # evita dos replays simultáneos
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=values,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return common.http(409, {"error": "event changed concurrently, retry"})
        raise

    _enqueue(event_id)
    common.log("info", "event replayed", id=event_id, corrected=new_body is not None)
    return common.http(202, {"id": event_id, "status": "en_cola", "corrected_body": new_body is not None})


ROUTES = {
    ("POST", "/webhook/{source}"): receive_webhook,
    ("GET", "/events"): list_events,
    ("GET", "/events/{id}"): get_event,
    ("POST", "/events/{id}/replay"): replay_event,
}


def handler(event, context):
    fn = ROUTES.get((event.get("httpMethod"), event.get("resource")))
    if not fn:
        return common.http(404, {"error": "route not found"})
    return fn(event)
