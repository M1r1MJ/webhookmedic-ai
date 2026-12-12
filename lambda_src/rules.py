"""Diagnóstico por reglas (gratis, determinista). Se ejecuta siempre antes de Nova Lite."""

SIGNATURE_RULES = {
    "falta_firma": (
        "No llegó el header X-Signature.",
        ["Verifica que el emisor tenga activada la firma de webhooks.",
         "Revisa que ningún proxy elimine headers personalizados."],
    ),
    "falta_timestamp": (
        "No llegó el header X-Timestamp (o no es numérico).",
        ["El emisor debe mandar X-Timestamp en segundos epoch junto con la firma."],
    ),
    "timestamp_fuera_de_ventana": (
        "El timestamp está a más de 5 minutos de la hora actual: el evento es viejo, "
        "fue reenviado manualmente o el reloj del emisor está desfasado.",
        ["Sincroniza el reloj del emisor (NTP).",
         "Si es un reenvío legítimo, usa POST /events/{id}/replay en lugar de reenviar el request crudo."],
    ),
    "formato_firma_invalido": (
        "El header X-Signature no tiene el formato 'sha256=<hex>'.",
        ["Corrige el formato de la firma en el emisor."],
    ),
    "firma_no_coincide": (
        "La firma HMAC no coincide: el secreto es distinto, o el cuerpo cambió después de firmarse "
        "(re-serializar el JSON, cambiar espacios o el orden de las llaves rompe la firma).",
        ["Confirma que emisor y receptor usan el mismo secreto (SSM /webhookmedic/hmac-secret).",
         "Firma exactamente los bytes que envías: f'{timestamp}.{body}'.",
         "No vuelvas a serializar el JSON entre firmar y enviar."],
    ),
}


def to_pointer(field: str) -> str:
    """'customer.rfc' -> '/customer/rfc'; 'items[0].qty' -> '/items/0/qty'."""
    return "/" + field.replace("[", ".").replace("]", "").replace(".", "/").strip("/")


def diagnose_signature(reason: str) -> dict:
    explanation, actions = SIGNATURE_RULES.get(
        reason, ("Firma inválida por un motivo no clasificado.", ["Revisa la configuración de firma."])
    )
    return {
        "source": "reglas",
        "category": "firma",
        "rule": reason,
        "severity": "high",
        "retryable": False,
        "confidence": 0.95,
        "explanation": explanation,
        "actions": actions,
    }


def diagnose_delivery(status_code: int | None, error: str | None, erp_body: dict | None) -> dict:
    """Clasifica una falla al entregar el evento al ERP."""
    erp_body = erp_body or {}

    def out(rule, category, severity, retryable, confidence, explanation, actions):
        return {"source": "reglas", "category": category, "rule": rule, "severity": severity,
                "retryable": retryable, "confidence": confidence,
                "explanation": explanation, "actions": actions}

    if error == "payload_no_json":
        return out("payload_no_json", "payload", "high", False, 0.95,
                   "El cuerpo del webhook no es JSON válido, el ERP no puede procesarlo.",
                   ["Corrige el emisor para que envíe JSON válido.",
                    "Reenvía con POST /events/{id}/replay y un body corregido."])
    if error == "timeout":
        return out("timeout", "disponibilidad", "medium", True, 0.85,
                   "El ERP no respondió a tiempo.",
                   ["Se reintenta automáticamente con backoff.",
                    "Si persiste, revisa la latencia del ERP."])
    if status_code is None:
        return out("error_de_invocacion", "disponibilidad", "high", True, 0.6,
                   f"No se pudo contactar al ERP: {error}",
                   ["Se reintenta automáticamente.", "Revisa los logs del worker."])
    if status_code in (401, 403):
        return out("auth_erp", "autenticacion", "high", False, 0.9,
                   "El ERP rechazó las credenciales de la integración.",
                   ["Revisa o rota las credenciales que usa la integración con el ERP."])
    if status_code == 409:
        return out("duplicado", "idempotencia", "low", False, 0.85,
                   "El ERP indica que el pedido ya existe (posible evento duplicado).",
                   ["Verifica si el pedido ya está en el ERP antes de reenviar."])
    if status_code == 422 or (status_code == 400 and erp_body.get("fields")):
        missing = [str(f) for f in erp_body.get("missing") or []]
        invalid = [str(f) for f in erp_body.get("invalid") or []]
        if not missing and not invalid:  # ERP que no distingue: no afirmamos ni "falta" ni "inválido"
            unknown = [str(f) for f in erp_body.get("fields") or []]
        else:
            unknown = []

        parts = []
        if missing:
            parts.append(f"falta el campo {', '.join(missing)}" if len(missing) == 1
                         else f"faltan los campos {', '.join(missing)}")
        if invalid:
            parts.append(f"el campo {', '.join(invalid)} tiene un valor inválido" if len(invalid) == 1
                         else f"los campos {', '.join(invalid)} tienen valores inválidos")
        if unknown:
            parts.append(f"hay un problema con {', '.join(unknown)}")
        explanation = "El ERP rechazó el pedido: " + "; ".join(parts) + "." if parts \
            else "El ERP rechazó el pedido por datos inválidos."

        actions = ([f"Agrega {f} al pedido." for f in missing]
                   + [f"Corrige el valor de {f}." for f in invalid]
                   + [f"Revisa {f}." for f in unknown]
                   + ["Reenvía con POST /events/{id}/replay y el body corregido."])
        rule = out("campo_faltante" if missing and not invalid else "validacion_payload",
                   "payload", "high", False, 0.9 if (missing or invalid) else 0.7,
                   explanation, actions)
        rule["facts"] = {"missing_fields": missing, "invalid_fields": invalid, "unclassified_fields": unknown}
        rule["patch"] = ([{"op": "add", "path": to_pointer(f)} for f in missing]
                         + [{"op": "replace", "path": to_pointer(f)} for f in invalid])
        return rule
    if status_code == 429:
        return out("rate_limit", "capacidad", "medium", True, 0.9,
                   "El ERP está limitando la tasa de peticiones (429).",
                   ["Se reintenta automáticamente con backoff.",
                    "Si es frecuente, reduce la concurrencia del worker."])
    if status_code >= 500:
        return out("error_servidor_erp", "disponibilidad", "medium", True, 0.8,
                   f"El ERP falló internamente (HTTP {status_code}).",
                   ["Se reintenta automáticamente; si llega a la DLQ, reenvía cuando el ERP se recupere."])
    if 400 <= status_code < 500:
        return out("error_cliente", "payload", "medium", False, 0.5,
                   f"El ERP rechazó la petición (HTTP {status_code}).",
                   ["Revisa la respuesta del ERP y corrige el pedido."])
    return out("desconocido", "otro", "medium", False, 0.3,
               f"Respuesta inesperada del ERP (HTTP {status_code}).", ["Revisa los logs."])
