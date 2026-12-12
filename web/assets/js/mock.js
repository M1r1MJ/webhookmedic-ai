/* ==========================================================================
   Hospital simulado (solo para revisar el diseño en local, sin AWS).
   Imita las respuestas reales de la API: mismas formas de datos y estados.
   Todos los datos son sintéticos.
   ========================================================================== */
(function () {
  "use strict";

  const now = () => Date.now();
  const uuid = () =>
    "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
    });
  const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
  const clone = (o) => JSON.parse(JSON.stringify(o));

  const CATALOG = [
    ["SKU-CAFE-500", 189.0], ["SKU-TAZA-01", 149.5], ["SKU-FILTRO-100", 59.9], ["SKU-MOLINO-X", 1299.0],
  ];
  const NAMES = ["Lucía Hernández", "Mateo Ramírez", "Ximena Torres", "Diego Morales", "Valeria Cruz",
                 "Santiago Flores", "Regina Ortiz", "Emiliano Vargas", "Camila Reyes", "Leonardo Jiménez"];

  function makeOrder(scenario) {
    const n = 1000 + Math.floor(Math.random() * 9000);
    const items = [...CATALOG].sort(() => Math.random() - 0.5).slice(0, 1 + Math.floor(Math.random() * 3))
      .map(([sku, price]) => ({ sku, qty: 1 + Math.floor(Math.random() * 3), price }));
    const total = Math.round(items.reduce((s, i) => s + i.qty * i.price, 0) * 100) / 100;
    const order = {
      order_id: "ORD-" + uuid().slice(0, 8).toUpperCase(),
      created_at: Math.floor(now() / 1000),
      customer: { name: pick(NAMES), email: `cliente${n}@ejemplo.com`, rfc: `XAXX01010${n % 10}000` },
      items, currency: "MXN", total,
    };
    if (scenario === "bad_payload") { order.total = Math.round(total * 0.9 * 100) / 100; delete order.customer.email; }
    if (scenario === "missing_rfc") delete order.customer.rfc;
    return order;
  }

  /* ---------- Reglas (copia simplificada de lambda_src/rules.py) ---------- */
  const SIGNATURE = {
    falta_firma: ["No llegó el header X-Signature.", ["Verifica que el emisor tenga activada la firma de webhooks."]],
    timestamp_fuera_de_ventana: [
      "El timestamp está a más de 5 minutos de la hora actual: el evento es viejo, fue reenviado manualmente o el reloj del emisor está desfasado.",
      ["Sincroniza el reloj del emisor (NTP).", "Si es un reenvío legítimo, usa Reenviar desde el expediente."]],
    firma_no_coincide: [
      "La firma HMAC no coincide: el secreto es distinto, o el cuerpo cambió después de firmarse.",
      ["Confirma que emisor y receptor usan el mismo secreto.", "Firma exactamente los bytes que envías.", "No vuelvas a serializar el JSON entre firmar y enviar."]],
  };
  function ruleSignature(reason) {
    const [explanation, actions] = SIGNATURE[reason];
    return { source: "reglas", category: "firma", rule: reason, severity: "high", retryable: false, confidence: 0.95, explanation, actions };
  }
  const ptr = (f) => "/" + f.replace(/\[/g, ".").replace(/\]/g, "").split(".").join("/");
  function ruleDelivery(status, erpBody) {
    const base = (rule, category, retryable, explanation, actions) =>
      ({ source: "reglas", category, rule, severity: retryable ? "medium" : "high", retryable, confidence: 0.85, explanation, actions });
    if (status === 422) {
      const missing = erpBody.missing || [], invalid = erpBody.invalid || [];
      const parts = [];
      if (missing.length) parts.push((missing.length === 1 ? "falta el campo " : "faltan los campos ") + missing.join(", "));
      if (invalid.length) parts.push((invalid.length === 1 ? "el campo " + invalid[0] + " tiene un valor inválido" : "los campos " + invalid.join(", ") + " tienen valores inválidos"));
      const r = base(missing.length && !invalid.length ? "campo_faltante" : "validacion_payload", "payload", false,
        "El ERP rechazó el pedido: " + parts.join("; ") + ".",
        [...missing.map((f) => `Agrega ${f} al pedido.`), ...invalid.map((f) => `Corrige el valor de ${f}.`), "Reenvía con el body corregido."]);
      r.facts = { missing_fields: missing, invalid_fields: invalid, unclassified_fields: [] };
      r.patch = [...missing.map((f) => ({ op: "add", path: ptr(f) })), ...invalid.map((f) => ({ op: "replace", path: ptr(f) }))];
      return r;
    }
    if (status === 429) return base("rate_limit", "capacidad", true, "El ERP está limitando la tasa de peticiones (429).", ["Se reintenta automáticamente con backoff."]);
    if (status === 401) return base("auth_erp", "autenticacion", false, "El ERP rechazó las credenciales de la integración.", ["Revisa o rota las credenciales de la integración con el ERP."]);
    if (status === 409) return base("duplicado", "idempotencia", false, "El ERP indica que el pedido ya existe (posible evento duplicado).", ["Verifica si el pedido ya está en el ERP antes de reenviar."]);
    if (status === null) return base("timeout", "disponibilidad", true, "El ERP no respondió a tiempo.", ["Se reintenta automáticamente con backoff.", "Si persiste, revisa la latencia del ERP."]);
    return base("error_servidor_erp", "disponibilidad", true, `El ERP falló internamente (HTTP ${status}).`,
      ["Se reintenta automáticamente; si llega a terapia intensiva (DLQ), reenvía cuando el ERP se recupere."]);
  }

  /* ---------- "Nova Lite" de utilería: textos como los que devuelve el modelo ---------- */
  function fakeNova(rule) {
    const facts = rule.facts || {};
    if (rule.rule === "campo_faltante") {
      const f = facts.missing_fields[0];
      const label = f === "customer.rfc" ? "el RFC del cliente" : f === "customer.email" ? "el correo del cliente" : `el campo ${f}`;
      return {
        plain_explanation: `El ERP rechazó el pedido porque falta ${label}. Desde que el ERP actualizó su contrato, este dato es obligatorio para facturar.`,
        probable_cause: `La tienda envía el pedido sin ${facts.missing_fields.join(", ")}, que el ERP ahora exige.`,
        fix_steps: [`Agrega ${label} al pedido.`, "Pide a la tienda que incluya ese campo en todos los pedidos nuevos.", "Reenvía este pedido con la receta aplicada."],
        suggested_patch: rule.patch.map((p) => ({ ...p, value_hint: f === "customer.rfc" ? "RFC del cliente (13 caracteres)" : "valor del campo" })),
        retry_will_help: false, rules_enforced: [],
      };
    }
    if (rule.rule === "validacion_payload") {
      return {
        plain_explanation: "El pedido llegó con datos que no cuadran: " + [...(facts.missing_fields || []).map((f) => `falta ${f}`), ...(facts.invalid_fields || []).map((f) => `${f} es incorrecto`)].join(" y ") + ". El ERP no puede registrarlo así.",
        probable_cause: "La tienda calculó mal el total o dejó campos vacíos al generar el pedido.",
        fix_steps: ["Completa los campos faltantes.", "Recalcula el total como la suma de cantidad × precio.", "Reenvía el pedido corregido."],
        suggested_patch: rule.patch.map((p) => ({ ...p, value_hint: p.path === "/total" ? "suma de qty × price" : "correo del cliente" })),
        retry_will_help: false, rules_enforced: [],
      };
    }
    if (rule.category === "disponibilidad" || rule.category === "capacidad") {
      return {
        plain_explanation: "El pedido está bien; el problema es que el ERP no está disponible en este momento. Ya lo intentamos varias veces sin éxito.",
        probable_cause: "Caída o saturación temporal del servicio del ERP.",
        fix_steps: ["Confirma con el equipo del ERP que el servicio volvió.", "Cuando esté sano, reenvía el pedido tal cual: no necesita cambios."],
        suggested_patch: [], retry_will_help: true, rules_enforced: [],
      };
    }
    return null;
  }

  /* ---------- Estado del hospital ---------- */
  const store = { events: [], erpMode: "ok" };

  function newEvent(source, body, extra) {
    const t = extra.received_at || now();
    return Object.assign({
      id: uuid(), source, received_at: t, updated_at: t, body, headers: { "content-type": "application/json", "x-signature": "[REDACTED]" },
      signature_valid: true, attempts: 0, replays: 0, history: [],
    }, extra);
  }
  const push = (ev, status, detail, ts) => {
    ev.status = status; ev.updated_at = ts || now();
    ev.history.push({ ts: ev.updated_at, status, detail });
  };

  function erpCall(order) {
    const mode = store.erpExpires && Date.now() / 1000 >= store.erpExpires ? "ok" : store.erpMode; // vencido = sano
    if (mode === "http_503") return { status: 503, body: { error: "service_unavailable" } };
    if (mode === "http_500") return { status: 500, body: { error: "internal_error" } };
    if (mode === "http_429") return { status: 429, body: { error: "too_many_requests" } };
    if (mode === "http_401") return { status: 401, body: { error: "invalid_credentials" } };
    if (mode === "http_409") return { status: 409, body: { error: "duplicate_order" } };
    if (mode === "timeout") return { status: null, body: null, error: "timeout" };
    if (mode === "random" && Math.random() < 0.3) return pick([{ status: 503, body: { error: "service_unavailable" } }, { status: 429, body: { error: "too_many_requests" } }]);
    const missing = [], invalid = [];
    const c = order.customer || {};
    if (!c.email) missing.push("customer.email");
    if (mode === "schema_v2" && !c.rfc) missing.push("customer.rfc");
    if (mode === "schema_v2" && c.rfc && !/^.{12,13}$/.test(c.rfc)) invalid.push("customer.rfc");
    const sum = Math.round((order.items || []).reduce((s, i) => s + i.qty * i.price, 0) * 100) / 100;
    if (Math.abs(sum - order.total) > 0.01 && !missing.length) invalid.push("total");
    if (missing.length || invalid.length) return { status: 422, body: { error: "validation_error", missing, invalid, fields: [...missing, ...invalid] } };
    return { status: 201, body: { erp_id: "ERP-" + uuid().replace(/-/g, "").slice(0, 10).toUpperCase(), order_id: order.order_id } };
  }

  const BACKOFF = [2500, 5000]; // acelerado para la demo (en AWS: 10 s y 30 s)
  function process(ev) {
    if (!["en_cola", "reintentando"].includes(ev.status)) return;
    ev.attempts += 1;
    let order;
    try { order = JSON.parse(ev.body); } catch { order = null; }
    const res = order ? erpCall(order) : { status: null, error: "payload_no_json" };
    if (res.status && res.status >= 200 && res.status < 300) {
      ev.erp_response = JSON.stringify(res.body);
      push(ev, "entregado", `ERP HTTP ${res.status}`);
      return;
    }
    const rule = ruleDelivery(res.status ?? null, res.body || {});
    const ai = fakeNova(rule);
    ev.diagnosis = { rules: rule, ai, ai_cache_hit: Math.random() < 0.4, ai_error: ai ? null : "sin_texto" };
    ev.diagnosis_category = rule.category;
    ev.last_error = { status_code: res.status ?? null, error: res.error || null, erp_body: res.body || null, attempt: ev.attempts };
    const detail = `${rule.rule} (HTTP ${res.status ?? "—"})`;
    if (rule.retryable && ev.attempts >= 3) push(ev, "en_dlq", detail);
    else if (rule.retryable) { push(ev, "reintentando", detail); setTimeout(() => process(ev), BACKOFF[ev.attempts - 1] || 5000); }
    else push(ev, "fallido", detail);
  }

  function receive(order, scenario) {
    const body = JSON.stringify(order);
    const badSig = { bad_signature: "firma_no_coincide", tampered: "firma_no_coincide", expired_timestamp: "timestamp_fuera_de_ventana", missing_signature: "falta_firma" }[scenario];
    if (badSig) {
      const rule = ruleSignature(badSig);
      const ev = newEvent("tienda", scenario === "tampered" ? body.replace('"currency":"MXN"', '"currency":"USD"') : body,
        { signature_valid: false, signature_error: badSig, diagnosis: { rules: rule, ai: null }, diagnosis_category: "firma" });
      push(ev, "firma_invalida", badSig);
      store.events.unshift(ev);
      return { http: 401, response: { id: ev.id, status: "firma_invalida", reason: badSig } };
    }
    const ev = newEvent("tienda", body, {});
    push(ev, "en_cola", "firma valida");
    store.events.unshift(ev);
    setTimeout(() => process(ev), 1800);
    return { http: 202, response: { id: ev.id, status: "en_cola" } };
  }

  /* ---------- Pacientes iniciales (para que el tablero no arranque vacío) ---------- */
  function seed() {
    const ago = (min) => now() - min * 60000;
    const delivered = (min) => {
      const ev = newEvent("tienda", JSON.stringify(makeOrder("ok")), { received_at: ago(min) });
      ev.attempts = 1; ev.erp_response = JSON.stringify({ erp_id: "ERP-" + uuid().slice(0, 10).toUpperCase() });
      push(ev, "en_cola", "firma valida", ago(min)); push(ev, "entregado", "ERP HTTP 201", ago(min) + 4000);
      return ev;
    };
    const failed = (min, scenario, mode) => {
      store.erpMode = mode;
      const ev = newEvent("tienda", JSON.stringify(makeOrder(scenario)), { received_at: ago(min) });
      push(ev, "en_cola", "firma valida", ago(min));
      ev.status = "en_cola";
      process(ev);
      if (ev.status === "reintentando") { process(ev); process(ev); }
      ev.history.forEach((h, i) => { h.ts = ago(min) + i * 9000; });
      ev.updated_at = ev.history[ev.history.length - 1].ts;
      return ev;
    };
    const healed = () => { // falló por falta de RFC, se le aplicó la receta y recibió el alta
      const ev = failed(38, "missing_rfc", "schema_v2");
      const fixed = JSON.parse(ev.body); fixed.customer.rfc = "XAXX010101000";
      ev.original_body = ev.body; ev.body = JSON.stringify(fixed); ev.replays = 1;
      push(ev, "en_cola", "replay con body corregido", ago(31)); push(ev, "entregado", "ERP HTTP 201", ago(31) + 3500);
      ev.attempts = 1; ev.erp_response = JSON.stringify({ erp_id: "ERP-7C1E04B9A2", order_id: fixed.order_id });
      return ev;
    };
    const events = [
      delivered(52), delivered(47),
      failed(41, "bad_payload", "ok"),
      healed(),
      (() => { receive(makeOrder("ok"), "bad_signature"); const ev = store.events.shift(); ev.received_at = ev.updated_at = ago(28); ev.history[0].ts = ago(28); return ev; })(),
      failed(19, "ok", "http_503"),
      delivered(12),
      failed(6, "missing_rfc", "schema_v2"),
      delivered(2),
    ];
    // folios fijos para los dos pacientes de la demo estrella (enlaces estables)
    events[3].id = "3f1c0351-7a2e-4b9d-8c41-2e5f9a6b0d17";   // recibió el alta tras la receta
    events[7].id = "8a5350be-1d4c-4e7a-9b32-6c0f8e2a5d91";   // le falta el RFC: necesita receta
    store.erpMode = "ok";
    store.events = events.reverse();
  }
  seed();

  /* ---------- API simulada (misma interfaz que la real) ---------- */
  const delay = (v, ms = 220 + Math.random() * 260) => new Promise((r) => setTimeout(() => r(clone(v)), ms));
  const LIST_FIELDS = ["id", "source", "status", "attempts", "replays", "diagnosis_category", "updated_at", "received_at"];

  window.WebhookMedicMock = {
    label: "Datos de ejemplo",
    async listEvents({ limit = 50 } = {}) {
      const items = store.events.slice(0, limit).map((e) => Object.fromEntries(LIST_FIELDS.map((k) => [k, e[k]])));
      return delay({ items, next_cursor: null });
    },
    async getEvent(id) {
      const ev = store.events.find((e) => e.id === id);
      if (!ev) throw Object.assign(new Error("not found"), { status: 404 });
      const out = clone(ev);
      out.diagnosis = out.diagnosis || null;
      return delay(out);
    },
    async replay(id, body) {
      const ev = store.events.find((e) => e.id === id);
      if (!ev) throw Object.assign(new Error("not found"), { status: 404 });
      if (!["fallido", "en_dlq", "firma_invalida"].includes(ev.status)) throw Object.assign(new Error("No se puede reenviar en este estado"), { status: 409 });
      if (body !== undefined) { if (!ev.original_body) ev.original_body = ev.body; ev.body = typeof body === "string" ? body : JSON.stringify(body); }
      ev.attempts = 0; ev.replays += 1;
      push(ev, "en_cola", "replay" + (body !== undefined ? " con body corregido" : ""));
      setTimeout(() => process(ev), 1800);
      return delay({ id, status: "en_cola", corrected_body: body !== undefined });
    },
    async simulate({ scenario = "ok", count = 1 } = {}) {
      const results = [];
      for (let i = 0; i < count; i++) {
        const order = makeOrder(scenario);
        results.push({ order_id: order.order_id, scenario, ...receive(order, scenario) });
      }
      return delay({ sent: results.length, results }, 500);
    },
    // Igual que la API real: todo modo de falla vence a los 10 minutos y el ERP vuelve a "ok".
    async setErpMode(mode) {
      store.erpMode = mode;
      store.erpExpires = mode === "ok" ? null : Math.floor(Date.now() / 1000) + 600;
      return delay({ mode, failure_rate: 0.3, ...(store.erpExpires ? { expires_at: store.erpExpires } : {}) });
    },
    async getErpMode() {
      if (store.erpExpires && Date.now() / 1000 >= store.erpExpires) { store.erpMode = "ok"; store.erpExpires = null; }
      return delay({ mode: store.erpMode, failure_rate: 0.3, ...(store.erpExpires ? { expires_at: store.erpExpires } : {}) }, 80);
    },
  };
})();
