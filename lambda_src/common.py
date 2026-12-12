"""Utilidades compartidas por todas las Lambdas de WebhookMedic AI."""
import decimal
import hashlib
import hmac
import json
import os
import re
import time

import boto3
from botocore.config import Config

EVENTS_TABLE = os.environ.get("EVENTS_TABLE", "")
CACHE_TABLE = os.environ.get("CACHE_TABLE", "")
QUEUE_URL = os.environ.get("QUEUE_URL", "")
HMAC_PARAM = os.environ.get("HMAC_PARAM", "/webhookmedic/hmac-secret")
EVENT_TTL_DAYS = int(os.environ.get("EVENT_TTL_DAYS", "30"))
# Único origen web autorizado (CORS). Vacío = sin cabeceras CORS (solo clientes no navegador).
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "")

_cfg = Config(retries={"max_attempts": 3, "mode": "standard"})
_clients: dict = {}


def client(name: str, config: Config | None = None):
    """Un cliente por servicio y por Lambda (se reutiliza entre invocaciones)."""
    if name not in _clients:
        _clients[name] = boto3.client(name, config=config or _cfg)
    return _clients[name]


def table(name: str):
    key = ("table", name)
    if key not in _clients:
        _clients[key] = boto3.resource("dynamodb", config=_cfg).Table(name)
    return _clients[key]


def now_ms() -> int:
    return int(time.time() * 1000)


def ttl_epoch(days: int = EVENT_TTL_DAYS) -> int:
    return int(time.time()) + days * 86400


# --------------------------------------------------------------------------- #
# Secreto HMAC (SSM SecureString), cacheado 5 min en memoria de la Lambda
# --------------------------------------------------------------------------- #
_secret_cache = {"value": None, "at": 0.0}


def get_hmac_secret() -> bytes:
    if _secret_cache["value"] is None or time.time() - _secret_cache["at"] > 300:
        resp = client("ssm").get_parameter(Name=HMAC_PARAM, WithDecryption=True)
        _secret_cache["value"] = resp["Parameter"]["Value"].encode("utf-8")
        _secret_cache["at"] = time.time()
    return _secret_cache["value"]


# --------------------------------------------------------------------------- #
# Firma HMAC: X-Signature: sha256=<hex(HMAC_SHA256(secret, f"{timestamp}.{body}"))>
#             X-Timestamp: <epoch segundos>
# --------------------------------------------------------------------------- #
SIGNATURE_TOLERANCE_S = 300


def sign(secret: bytes, timestamp: str, body: str) -> str:
    mac = hmac.new(secret, f"{timestamp}.{body}".encode("utf-8"), hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def verify_signature(secret: bytes, headers: dict, body: str, now: float | None = None) -> str | None:
    """Devuelve None si la firma es válida, o el motivo del fallo."""
    sig = headers.get("x-signature")
    ts = headers.get("x-timestamp")
    if not sig:
        return "falta_firma"
    if not ts or not ts.isdigit():
        return "falta_timestamp"
    now = time.time() if now is None else now
    if abs(now - int(ts)) > SIGNATURE_TOLERANCE_S:
        return "timestamp_fuera_de_ventana"
    if not sig.startswith("sha256="):
        return "formato_firma_invalido"
    if not hmac.compare_digest(sign(secret, ts, body), sig):
        return "firma_no_coincide"
    return None


# --------------------------------------------------------------------------- #
# Redacción: nunca guardamos ni mandamos al modelo secretos o PII en claro
# --------------------------------------------------------------------------- #
SENSITIVE_HEADER = re.compile(
    r"^(authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-signature|"
    r".*secret.*|.*token.*)$",
    re.IGNORECASE,
)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE = re.compile(r"\+?\d[\d\s-]{8,}\d")


def redact_headers(headers: dict) -> dict:
    keep = {}
    for k, v in headers.items():
        keep[k] = "[REDACTED]" if SENSITIVE_HEADER.match(k) else str(v)[:256]
    return keep


def mask_pii(obj):
    if isinstance(obj, dict):
        return {k: ("[RFC]" if k.lower() == "rfc" and isinstance(v, str) else mask_pii(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_pii(v) for v in obj]
    if isinstance(obj, str):
        return PHONE.sub("[TELEFONO]", EMAIL.sub("[EMAIL]", obj))
    return obj


# --------------------------------------------------------------------------- #
# HTTP helpers (API Gateway REST, integración proxy)
# --------------------------------------------------------------------------- #
def _json_default(o):
    if isinstance(o, decimal.Decimal):
        return int(o) if o == o.to_integral_value() else float(o)
    if isinstance(o, set):
        return list(o)
    raise TypeError(type(o))


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=_json_default)


def http(status: int, body: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if ALLOWED_ORIGIN:
        headers["Access-Control-Allow-Origin"] = ALLOWED_ORIGIN
        headers["Vary"] = "Origin"
    return {"statusCode": status, "headers": headers, "body": dumps(body)}


def lower_headers(event: dict) -> dict:
    return {k.lower(): v for k, v in (event.get("headers") or {}).items() if v is not None}


def log(level: str, msg: str, **fields):
    print(dumps({"level": level, "msg": msg, **fields}))
