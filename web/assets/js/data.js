/* ==========================================================================
   Capa de datos.
   - Si existe web/config.js (lo genera scripts/write_web_config.py al publicar y está
     ignorado por git) se usa la API real con la key de demo.
   - Si no, se usa el hospital simulado (mock.js), útil para diseñar sin AWS.
     Con ?ejemplo en la URL se fuerzan los datos de ejemplo aunque exista config.js.
   Las dos fuentes exponen la misma interfaz y devuelven las mismas formas.
   ========================================================================== */
(function () {
  "use strict";

  const cfg = window.WEBHOOKMEDIC_CONFIG || {};
  const forceDemo = new URLSearchParams(location.search).has("ejemplo");
  if (!cfg.apiUrl || !cfg.apiKey || forceDemo) {
    window.WebhookMedicData = window.WebhookMedicMock;
    return;
  }

  const base = String(cfg.apiUrl).replace(/\/+$/, "");
  const MESSAGES = {
    403: "La key de demo no es válida o falta.",
    429: "Se alcanzó el límite de llamadas de la demo; intenta más tarde.",
    502: "El servicio respondió con un error.",
    504: "El servicio tardó demasiado en responder.",
  };

  async function call(method, path, body) {
    let res;
    try {
      res = await fetch(base + path, {
        method,
        headers: { "x-api-key": cfg.apiKey, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
        body: body !== undefined ? JSON.stringify(body) : undefined,
        mode: "cors",
        credentials: "omit",
        cache: "no-store",
      });
    } catch {
      throw Object.assign(new Error("Sin conexión con la API."), { status: 0 });
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data.error || MESSAGES[res.status] || data.message || `Error HTTP ${res.status}`;
      throw Object.assign(new Error(msg), { status: res.status, data });
    }
    return data;
  }

  window.WebhookMedicData = {
    label: "API en AWS",
    listEvents: ({ limit = 50 } = {}) => call("GET", `/events?limit=${encodeURIComponent(limit)}`),
    getEvent: (id) => call("GET", `/events/${encodeURIComponent(id)}`),
    replay: (id, body) => call("POST", `/events/${encodeURIComponent(id)}/replay`, body === undefined ? {} : { body }),
    simulate: ({ scenario = "ok", count = 1 } = {}) => call("POST", "/simulate", { scenario, count }),
    setErpMode: (mode) => call("PUT", "/erp-mode", { mode }),
    getErpMode: () => call("GET", "/erp-mode"),
  };
})();
