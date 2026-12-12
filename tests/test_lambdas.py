import json
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lambda_src"))
import api  # noqa: E402
import common  # noqa: E402
import erp  # noqa: E402
import nova  # noqa: E402
import rules  # noqa: E402
import worker  # noqa: E402

SECRET = b"test-secret"


# ------------------------------- HMAC ------------------------------------- #
def _signed(body: str, ts: int | None = None, secret: bytes = SECRET) -> dict:
    ts = str(ts or int(time.time()))
    return {"x-timestamp": ts, "x-signature": common.sign(secret, ts, body)}


def test_signature_valid_and_invalid_cases():
    body = '{"a":1}'
    assert common.verify_signature(SECRET, _signed(body), body) is None
    assert common.verify_signature(SECRET, _signed(body, secret=b"otro"), body) == "firma_no_coincide"
    assert common.verify_signature(SECRET, _signed(body), body + " ") == "firma_no_coincide"
    assert common.verify_signature(SECRET, _signed(body, ts=int(time.time()) - 3600), body) \
        == "timestamp_fuera_de_ventana"
    assert common.verify_signature(SECRET, {"x-timestamp": "1"}, body) == "falta_firma"


def test_redaction():
    h = common.redact_headers({"x-signature": "sha256=abc", "content-type": "application/json"})
    assert h["x-signature"] == "[REDACTED]" and h["content-type"] == "application/json"
    masked = common.mask_pii({"customer": {"email": "a@b.com", "rfc": "XAXX010101000"}})
    assert masked == {"customer": {"email": "[EMAIL]", "rfc": "[RFC]"}}


# ------------------------------- API -------------------------------------- #
@pytest.fixture
def fake_aws(monkeypatch):
    tbl, sqs = MagicMock(), MagicMock()
    monkeypatch.setattr(common, "table", lambda name: tbl)
    monkeypatch.setattr(common, "client", lambda name, config=None: sqs)
    monkeypatch.setattr(common, "get_hmac_secret", lambda: SECRET)
    return tbl, sqs


def _webhook(body: str, headers: dict) -> dict:
    return {"httpMethod": "POST", "resource": "/webhook/{source}",
            "pathParameters": {"source": "tienda"}, "headers": headers, "body": body}


def test_webhook_valid_signature_is_queued(fake_aws):
    tbl, sqs = fake_aws
    body = '{"order_id":"X"}'
    res = api.handler(_webhook(body, {"X-Timestamp": _signed(body)["x-timestamp"],
                                      "X-Signature": _signed(body)["x-signature"]}), None)
    assert res["statusCode"] == 202
    item = tbl.put_item.call_args.kwargs["Item"]
    assert item["status"] == "en_cola" and item["headers"]["x-signature"] == "[REDACTED]"
    sqs.send_message.assert_called_once()


def test_webhook_invalid_signature_is_stored_not_queued(fake_aws):
    tbl, sqs = fake_aws
    body = '{"order_id":"X"}'
    res = api.handler(_webhook(body, {"X-Timestamp": str(int(time.time())),
                                      "X-Signature": "sha256=deadbeef"}), None)
    assert res["statusCode"] == 401
    item = tbl.put_item.call_args.kwargs["Item"]
    assert item["status"] == "firma_invalida"
    assert json.loads(item["diagnosis"])["rules"]["rule"] == "firma_no_coincide"
    sqs.send_message.assert_not_called()


def test_replay_rejects_delivered_event(fake_aws):
    tbl, _ = fake_aws
    tbl.get_item.return_value = {"Item": {"id": "x", "status": "entregado", "body": "{}"}}
    ev = {"httpMethod": "POST", "resource": "/events/{id}/replay",
          "pathParameters": {"id": "8d3c2b6e-0b9f-4f53-9a43-6a2f3f1b2c11"}}
    assert api.handler(ev, None)["statusCode"] == 409


def test_replay_failed_event_with_corrected_body(fake_aws):
    tbl, sqs = fake_aws
    tbl.get_item.return_value = {"Item": {"id": "x", "status": "fallido", "body": "{}"}}
    ev = {"httpMethod": "POST", "resource": "/events/{id}/replay",
          "pathParameters": {"id": "8d3c2b6e-0b9f-4f53-9a43-6a2f3f1b2c11"},
          "body": json.dumps({"body": {"order_id": "Y"}})}
    res = api.handler(ev, None)
    assert res["statusCode"] == 202 and json.loads(res["body"])["corrected_body"] is True
    sqs.send_message.assert_called_once()


# ------------------------------- ERP -------------------------------------- #
def _order(**over):
    o = {"order_id": "ORD-1", "customer": {"email": "a@b.com", "rfc": "XAXX010101000"},
         "items": [{"sku": "S", "qty": 2, "price": 10.0}], "currency": "MXN", "total": 20.0}
    o.update(over)
    return o


def test_erp_validation():
    assert erp.validate(_order()) == []
    assert "total (no coincide con la suma de items)" in erp.validate(_order(total=5))
    o = _order()
    del o["customer"]["rfc"]
    assert erp.validate(o) == [] and erp.validate(o, require_rfc=True) == ["customer.rfc"]


def test_erp_fixed_failure_mode(monkeypatch):
    monkeypatch.setattr(erp, "get_config", lambda: {"mode": "http_503"})
    assert erp.handler({"order": _order()}, None)["statusCode"] == 503


# ------------------------------- Reglas ----------------------------------- #
def test_rules_classification():
    assert rules.diagnose_delivery(503, None, {})["retryable"] is True
    assert rules.diagnose_delivery(422, None, {"fields": ["total"]})["retryable"] is False
    assert rules.diagnose_delivery(None, "timeout", None)["rule"] == "timeout"


# ------------------------------- Worker + Nova ---------------------------- #
def _record(receive_count=1):
    return {"messageId": "m1", "receiptHandle": "rh",
            "body": json.dumps({"event_id": "e1"}),
            "attributes": {"ApproximateReceiveCount": str(receive_count)}}


@pytest.fixture
def worker_env(monkeypatch):
    tbl, sqs = MagicMock(), MagicMock()
    tbl.get_item.return_value = {"Item": {"id": "e1", "status": "en_cola", "source": "tienda",
                                          "body": json.dumps(_order()), "attempts": 0}}
    monkeypatch.setattr(common, "table", lambda name: tbl)
    monkeypatch.setattr(common, "client", lambda name, config=None: sqs)
    monkeypatch.setattr(nova, "enrich", lambda *a, **k: {"ai": {"plain_explanation": "x"},
                                                         "cache_hit": False, "error": None})
    return tbl, sqs


def _last_status(tbl):
    return tbl.update_item.call_args.kwargs["ExpressionAttributeValues"][":s"]


def test_worker_delivered(worker_env, monkeypatch):
    tbl, _ = worker_env
    monkeypatch.setattr(worker, "call_erp", lambda *a: (201, {"erp_id": "E"}, None))
    assert worker.handler({"Records": [_record()]}, None) == {"batchItemFailures": []}
    assert _last_status(tbl) == "entregado"


def test_worker_retryable_then_dlq(worker_env, monkeypatch):
    tbl, sqs = worker_env
    monkeypatch.setattr(worker, "call_erp", lambda *a: (503, {"error": "service_unavailable"}, None))
    out = worker.handler({"Records": [_record(1)]}, None)
    assert out["batchItemFailures"] == [{"itemIdentifier": "m1"}]
    assert _last_status(tbl) == "reintentando"
    assert sqs.change_message_visibility.call_args.kwargs["VisibilityTimeout"] == 10

    tbl.get_item.return_value["Item"]["status"] = "reintentando"
    worker.handler({"Records": [_record(3)]}, None)
    assert _last_status(tbl) == "en_dlq"


def test_worker_permanent_failure_not_retried(worker_env, monkeypatch):
    tbl, _ = worker_env
    monkeypatch.setattr(worker, "call_erp", lambda *a: (422, {"error": "validation_error",
                                                               "fields": ["total"]}, None))
    assert worker.handler({"Records": [_record()]}, None) == {"batchItemFailures": []}
    assert _last_status(tbl) == "fallido"


def test_nova_uses_cache(monkeypatch):
    cache_tbl = MagicMock()
    cache_tbl.get_item.return_value = {"Item": {"response": json.dumps({"plain_explanation": "c"})}}
    monkeypatch.setattr(common, "table", lambda name: cache_tbl)
    bedrock = MagicMock()
    monkeypatch.setattr(nova, "_bedrock", lambda: bedrock)
    rule = rules.diagnose_delivery(422, None, {"fields": ["total"]})
    out = nova.enrich("tienda", rule, 422, {"error": "validation_error", "fields": ["total"]}, _order())
    assert out["cache_hit"] is True
    bedrock.converse.assert_not_called()


def test_nova_cache_key_ignores_order_data():
    rule = rules.diagnose_delivery(422, None, {"fields": ["total"]})
    body = {"error": "validation_error", "fields": ["total"]}
    assert nova.cache_key("tienda", rule, 422, body) == nova.cache_key("tienda", rule, 422, dict(body))
