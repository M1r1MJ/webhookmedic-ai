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
import lab  # noqa: E402
import nova  # noqa: E402
import rules  # noqa: E402
import store  # noqa: E402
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


def test_erp_validation_separates_missing_and_invalid():
    assert erp.validate(_order()) == {"missing": [], "invalid": []}
    assert erp.validate(_order(total=5))["invalid"] == ["total"]
    o = _order()
    del o["customer"]["rfc"]
    assert erp.validate(o) == {"missing": [], "invalid": []}
    assert erp.validate(o, require_rfc=True) == {"missing": ["customer.rfc"], "invalid": []}
    o["customer"]["rfc"] = "123"
    assert erp.validate(o, require_rfc=True) == {"missing": [], "invalid": ["customer.rfc"]}


def test_erp_422_body_reports_missing(monkeypatch):
    monkeypatch.setattr(erp, "get_config", lambda: {"mode": "schema_v2"})
    o = _order()
    del o["customer"]["rfc"]
    res = erp.handler({"order": o}, None)
    assert res["statusCode"] == 422
    assert res["body"]["missing"] == ["customer.rfc"] and res["body"]["invalid"] == []
    assert res["body"]["fields"] == ["customer.rfc"]


def test_erp_fixed_failure_mode(monkeypatch):
    monkeypatch.setattr(erp, "get_config", lambda: {"mode": "http_503"})
    assert erp.handler({"order": _order()}, None)["statusCode"] == 503


# ------------------------------- Reglas ----------------------------------- #
def test_rules_missing_field_facts_and_patch():
    rule = rules.diagnose_delivery(422, None, {"error": "validation_error", "missing": ["customer.rfc"],
                                               "invalid": [], "fields": ["customer.rfc"]})
    assert rule["rule"] == "campo_faltante"
    assert "falta el campo customer.rfc" in rule["explanation"]
    assert rule["facts"]["missing_fields"] == ["customer.rfc"]
    assert rule["patch"] == [{"op": "add", "path": "/customer/rfc"}]


def test_rules_invalid_field_uses_replace():
    rule = rules.diagnose_delivery(422, None, {"missing": [], "invalid": ["items[0].qty"]})
    assert rule["rule"] == "validacion_payload"
    assert "valor inválido" in rule["explanation"]
    assert rule["patch"] == [{"op": "replace", "path": "/items/0/qty"}]


def test_rules_legacy_fields_do_not_claim_missing_or_invalid():
    rule = rules.diagnose_delivery(422, None, {"fields": ["total"]})
    assert "falta" not in rule["explanation"] and "inválido" not in rule["explanation"]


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


# ------------------------- Nova no contradice a las reglas ----------------- #
MISSING_RULE = rules.diagnose_delivery(422, None, {"missing": ["customer.rfc"], "invalid": [],
                                                   "fields": ["customer.rfc"]})


def test_enforce_fixes_invalid_wording_and_replace_op():
    ai = {"plain_explanation": "El ERP rechazó el pedido porque el RFC del cliente es inválido.",
          "suggested_patch": [{"op": "replace", "path": "/customer/rfc", "value_hint": "RFC de 13 caracteres"}],
          "retry_will_help": True}
    fixed, fixes = nova.enforce_rules(ai, MISSING_RULE)
    assert "falta el campo customer.rfc" in fixed["plain_explanation"]
    assert "inválido" not in fixed["plain_explanation"]
    assert fixed["suggested_patch"] == [{"op": "add", "path": "/customer/rfc", "value_hint": "RFC de 13 caracteres"}]
    assert fixed["retry_will_help"] is False
    assert set(fixes) == {"plain_explanation", "suggested_patch", "retry_will_help"}


def test_enforce_keeps_consistent_answer():
    ai = {"plain_explanation": "Falta el RFC del cliente en el pedido.",
          "suggested_patch": [{"op": "add", "path": "/customer/rfc", "value_hint": "RFC del cliente"}],
          "retry_will_help": False}
    fixed, fixes = nova.enforce_rules(dict(ai), MISSING_RULE)
    assert fixes == [] and fixed["plain_explanation"] == ai["plain_explanation"]


def test_enforce_flags_missing_plus_invalid_wording():
    ai = {"plain_explanation": "Falta el RFC, que es incorrecto.", "suggested_patch": [], "retry_will_help": False}
    fixed, fixes = nova.enforce_rules(ai, MISSING_RULE)
    assert "plain_explanation" in fixes and "incorrecto" not in fixed["plain_explanation"]


def test_nova_prompt_sends_rules_as_facts_and_applies_guard(monkeypatch):
    cache_tbl = MagicMock()
    cache_tbl.get_item.return_value = {}
    monkeypatch.setattr(common, "table", lambda name: cache_tbl)
    bedrock = MagicMock()
    bedrock.converse.return_value = {
        "output": {"message": {"content": [{"text": json.dumps({
            "plain_explanation": "El RFC es inválido.", "probable_cause": "x", "fix_steps": [],
            "suggested_patch": [{"op": "replace", "path": "/customer/rfc"}], "retry_will_help": False})}]}},
        "usage": {"inputTokens": 10, "outputTokens": 5}}
    monkeypatch.setattr(nova, "_bedrock", lambda: bedrock)
    o = _order()
    del o["customer"]["rfc"]
    out = nova.enrich("tienda", MISSING_RULE, 422, {"missing": ["customer.rfc"], "invalid": []}, o)

    sent = json.loads(bedrock.converse.call_args.kwargs["messages"][0]["content"][0]["text"])
    assert sent["hechos_confirmados"]["missing_fields"] == ["customer.rfc"]
    assert sent["parche_base"] == [{"op": "add", "path": "/customer/rfc"}]
    assert "NUNCA contradigas" in bedrock.converse.call_args.kwargs["system"][0]["text"]
    assert out["ai"]["suggested_patch"][0]["op"] == "add"
    assert "falta" in out["ai"]["plain_explanation"]
    stored = json.loads(cache_tbl.put_item.call_args.kwargs["Item"]["response"])
    assert stored["suggested_patch"][0]["op"] == "add"  # en caché se guarda ya corregido


def test_cache_key_changes_with_prompt_version(monkeypatch):
    body = {"missing": ["customer.rfc"], "invalid": []}
    k1 = nova.cache_key("tienda", MISSING_RULE, 422, body)
    monkeypatch.setattr(nova, "PROMPT_VERSION", "999")
    assert nova.cache_key("tienda", MISSING_RULE, 422, body) != k1


# ------------------------- Consultorio (Fase 2) ---------------------------- #
import io  # noqa: E402


def _lab(method: str, resource: str, body=None) -> dict:
    return {"httpMethod": method, "resource": resource,
            "body": None if body is None else json.dumps(body)}


@pytest.fixture
def fake_clients(monkeypatch):
    clients = {"lambda": MagicMock(), "ssm": MagicMock()}
    monkeypatch.setattr(common, "client", lambda name, config=None: clients[name])
    return clients


def test_lab_lists_match_store_and_erp():
    assert lab.SCENARIOS == store.SCENARIOS
    assert lab.ERP_MODES == {"ok", "random", "schema_v2", "timeout"} | set(erp.FIXED)


def test_simulate_invokes_store_with_validated_input(fake_clients):
    fake_clients["lambda"].invoke.return_value = {
        "Payload": io.BytesIO(json.dumps({"sent": 2, "results": [{"order_id": "A"}, {"order_id": "B"}]}).encode())}
    resp = lab.handler(_lab("POST", "/simulate", {"scenario": "missing_rfc", "count": 2}), None)
    assert resp["statusCode"] == 200 and json.loads(resp["body"])["sent"] == 2
    sent = json.loads(fake_clients["lambda"].invoke.call_args.kwargs["Payload"])
    assert sent == {"scenario": "missing_rfc", "count": 2}


@pytest.mark.parametrize("body", [{"scenario": "rm -rf"}, {"count": 6}, {"count": 0}, {"count": "x"}])
def test_simulate_rejects_bad_input(fake_clients, body):
    resp = lab.handler(_lab("POST", "/simulate", body), None)
    assert resp["statusCode"] == 400
    fake_clients["lambda"].invoke.assert_not_called()


def test_simulate_reports_store_failure(fake_clients):
    fake_clients["lambda"].invoke.return_value = {"FunctionError": "Unhandled",
                                                   "Payload": io.BytesIO(b'{"errorMessage":"boom"}')}
    assert lab.handler(_lab("POST", "/simulate", {"scenario": "ok"}), None)["statusCode"] == 502


def test_put_erp_mode_writes_only_valid_modes(fake_clients):
    ok = lab.handler(_lab("PUT", "/erp-mode", {"mode": "schema_v2"}), None)
    assert ok["statusCode"] == 200
    kw = fake_clients["ssm"].put_parameter.call_args.kwargs
    assert kw["Name"] == lab.ERP_CONFIG_PARAM and kw["Overwrite"] is True and kw["Type"] == "String"
    saved = json.loads(kw["Value"])
    assert saved["mode"] == "schema_v2" and saved["failure_rate"] == 0.3
    assert 590 <= saved["expires_at"] - time.time() <= 610  # vence a los 10 minutos
    assert json.loads(ok["body"])["expires_at"] == saved["expires_at"]

    fake_clients["ssm"].put_parameter.reset_mock()
    for bad in ({"mode": "drop_table"}, {"mode": "random", "failure_rate": 2}, {}):
        assert lab.handler(_lab("PUT", "/erp-mode", bad), None)["statusCode"] == 400
    fake_clients["ssm"].put_parameter.assert_not_called()


def test_get_erp_mode(fake_clients):
    fake_clients["ssm"].get_parameter.return_value = {"Parameter": {"Value": '{"mode":"http_503"}'}}
    body = json.loads(lab.handler(_lab("GET", "/erp-mode"), None)["body"])
    assert body == {"mode": "http_503", "failure_rate": 0.3}


def test_cors_header_only_when_origin_configured(monkeypatch):
    monkeypatch.setattr(common, "ALLOWED_ORIGIN", "")
    assert "Access-Control-Allow-Origin" not in common.http(200, {})["headers"]
    monkeypatch.setattr(common, "ALLOWED_ORIGIN", "https://d123.cloudfront.net")
    assert common.http(200, {})["headers"]["Access-Control-Allow-Origin"] == "https://d123.cloudfront.net"


def test_put_erp_mode_ok_has_no_expiry(fake_clients):
    lab.handler(_lab("PUT", "/erp-mode", {"mode": "ok"}), None)
    assert "expires_at" not in json.loads(fake_clients["ssm"].put_parameter.call_args.kwargs["Value"])


def test_erp_mode_expires_back_to_ok():
    now = 1_000_000
    assert erp.effective_mode({"mode": "http_503", "expires_at": now + 1}, now) == "http_503"
    assert erp.effective_mode({"mode": "http_503", "expires_at": now}, now) == "ok"
    assert erp.effective_mode({"mode": "http_503", "expires_at": "basura"}, now) == "ok"
    assert erp.effective_mode({"mode": "schema_v2"}, now) == "schema_v2"  # config antigua sin vencimiento


def test_erp_handler_respects_expiry(monkeypatch):
    monkeypatch.setattr(erp, "get_config", lambda: {"mode": "http_503", "expires_at": time.time() - 5})
    assert erp.handler({"order": _order()}, None)["statusCode"] == 201


def test_get_erp_mode_reports_expired_as_ok(fake_clients):
    fake_clients["ssm"].get_parameter.return_value = {
        "Parameter": {"Value": json.dumps({"mode": "http_503", "expires_at": time.time() - 1})}}
    assert json.loads(lab.handler(_lab("GET", "/erp-mode"), None)["body"])["mode"] == "ok"
