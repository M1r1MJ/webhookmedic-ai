/* ==========================================================================
   WebhookMedic · Urgencias de integraciones — interfaz del operador
   HTML, CSS y JavaScript puro. Sin frameworks ni compilación.
   ========================================================================== */
(function () {
  "use strict";

  const API = window.WebhookMedicData;
  const POLL_MS = 12000;               // consulta periódica a la API
  const IDLE_MS = 5 * 60 * 1000;       // sin actividad del usuario: se detiene la consulta
  const TZ = "America/Mexico_City";

  /* ------------------------------------------------------------------------
     Vocabulario clínico
     ------------------------------------------------------------------------ */
  const STATUS = {
    en_cola:        { census: "En sala de espera",  stamp: "En espera",          tone: "wait",    hint: "Recién llegados, en fila",   legend: "Acaba de llegar y espera su turno para entrar al ERP." },
    reintentando:   { census: "En observación",     stamp: "En observación",     tone: "observe", hint: "Se reintentan solos",        legend: "El ERP falló por algo pasajero; reintentamos solos hasta 3 veces." },
    fallido:        { census: "Necesitan receta",   stamp: "Necesita receta",    tone: "alert",   hint: "Hay que corregirlos",        legend: "El ERP lo rechazó por algo que no se cura solo: hay que corregir el pedido y reenviarlo." },
    en_dlq:         { census: "Terapia intensiva",  stamp: "Terapia intensiva",  tone: "critical",hint: "Agotaron sus reintentos",    legend: "Agotó sus 3 intentos y quedó en la cola de mensajes fallidos (DLQ). Necesita reenvío." },
    firma_invalida: { census: "Sin identificación", stamp: "Sin identificación", tone: "unknown", hint: "Firma HMAC inválida",        legend: "Llegó con una firma que no coincide: no sabemos si de verdad viene de la tienda." },
    entregado:      { census: "De alta",            stamp: "De alta",            tone: "alta",    hint: "Entregados al ERP",          legend: "El ERP lo registró. Caso cerrado." },
  };
  const ALERT_TONES = ["alert", "critical", "unknown"];
  const ORDER = ["en_cola", "reintentando", "fallido", "en_dlq", "firma_invalida", "entregado"];
  const REPLAYABLE = ["fallido", "en_dlq", "firma_invalida"];

  const CATEGORY = {
    payload: "Datos del pedido", firma: "Firma no válida", disponibilidad: "ERP no disponible",
    capacidad: "ERP saturado", autenticacion: "Credenciales del ERP", idempotencia: "Pedido duplicado", otro: "Sin clasificar",
  };

  // [id, nombre, descripción, estado esperado ("" = depende del ERP)]
  const SCENARIOS = [
    ["ok", "Pedido sano", "Bien firmado y con todos sus datos.", "entregado"],
    ["missing_rfc", "Sin RFC", "Falta el RFC del cliente. Falla si el ERP exige el contrato nuevo.", ""],
    ["bad_payload", "Datos incompletos", "Sin correo del cliente y con un total que no cuadra.", "fallido"],
    ["bad_signature", "Firma falsa", "Firmado con un secreto que no es el nuestro.", "firma_invalida"],
    ["tampered", "Pedido alterado", "Alguien lo modificó después de firmarlo.", "firma_invalida"],
    ["expired_timestamp", "Firma vencida", "La firma es de hace una hora: fuera de la ventana de 5 minutos.", "firma_invalida"],
    ["missing_signature", "Sin firma", "Llega sin el header X-Signature.", "firma_invalida"],
  ];
  const ERP_MODES = [
    ["ok", "Sano", "Responde bien a todo pedido válido.", "alta"],
    ["schema_v2", "Contrato nuevo: exige RFC", "Rechaza con 422 los pedidos sin RFC.", "alert"],
    ["http_503", "Fuera de servicio (503)", "Falla siempre; los pacientes terminan en terapia intensiva.", "alert"],
    ["http_500", "Error interno (500)", "Falla siempre con error de servidor.", "alert"],
    ["http_429", "Saturado (429)", "Pide que bajemos el ritmo.", "alert"],
    ["timeout", "No responde (timeout)", "Tarda más de lo que esperamos.", "alert"],
    ["random", "Intermitente", "Falla 3 de cada 10 pedidos, al azar.", ""],
    ["http_401", "Credenciales rechazadas (401)", "No reconoce a la integración.", "alert"],
    ["http_409", "Pedido duplicado (409)", "Dice que el pedido ya existe.", "alert"],
  ];

  /* ------------------------------------------------------------------------
     Utilidades
     ------------------------------------------------------------------------ */
  const $ = (sel, root = document) => root.querySelector(sel);
  const h = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const folio = (id) => (id || "").slice(0, 8);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function fmtTime(ms, withDate) {
    if (!ms) return "—";
    const d = new Date(Number(ms));
    const time = d.toLocaleTimeString("es-MX", { timeZone: TZ, hour12: false });
    if (!withDate) return time;
    const date = d.toLocaleDateString("es-MX", { timeZone: TZ, day: "numeric", month: "short" });
    return `${date} · ${time}`;
  }

  /* Sello: nombre médico + estado técnico real, p. ej. "Terapia intensiva · en_dlq". */
  function stamp(status, opts = {}) {
    const m = STATUS[status] || { stamp: status, tone: "muted" };
    const tone = m.tone ? ` stamp--${m.tone}` : "";
    const tilt = opts.tilt ?? ((status.length * 7) % 5) - 3;
    const title = `${m.stamp} (estado técnico: ${status})`;
    return `<span class="stamp${tone}${opts.big ? " stamp--big" : ""}${opts.isNew ? " is-new" : ""}" style="--tilt:${tilt}deg" title="${h(title)}">` +
      `<b>${h(m.stamp)}</b><i>${h(status)}</i></span>`;
  }
  const isAlert = (status) => ALERT_TONES.includes(STATUS[status]?.tone);

  function parseJSON(s) { try { return JSON.parse(s); } catch { return null; } }

  /* Avisos: pequeños, abajo a la derecha, se cierran solos a los 4 s, máximo 3 a la vista. */
  const TOAST_MS = 4000;
  const TOAST_MAX = 3;
  function dismissToast(el) {
    if (!el || el.classList.contains("out")) return;
    el.classList.add("out");
    clearTimeout(el._t);
    setTimeout(() => { el.remove(); placeToasts(); }, 260);
  }
  /* Los avisos nunca cubren el monitor (ECG y lectura de latidos): si la pila lo cruzaría,
     se acomoda debajo del monitor cuando cabe, o encima de él cuando no. */
  const TOAST_GAP = 18;
  function placeToasts() {
    const box = $("#toasts"), mon = $("#monitor");
    if (!box || !mon) return;
    const h = box.offsetHeight;
    const r = mon.getBoundingClientRect();
    let bottom = TOAST_GAP;
    if (h && r.bottom > 0 && r.top < innerHeight) {
      const top = innerHeight - TOAST_GAP - h;                 // dónde quedaría la pila
      const overlaps = top < r.bottom && innerHeight - TOAST_GAP > r.top;
      if (overlaps) {
        const below = innerHeight - r.bottom - 12;           // espacio libre bajo el monitor
        bottom = below >= h + TOAST_GAP ? TOAST_GAP : innerHeight - r.top + 12;
      }
    }
    box.style.bottom = `${Math.round(bottom)}px`;
  }
  let toastRaf = 0;
  const queuePlaceToasts = () => { cancelAnimationFrame(toastRaf); toastRaf = requestAnimationFrame(placeToasts); };
  function toast(html, tone = "") {
    const box = $("#toasts");
    const el = document.createElement("div");
    el.className = `toast ${tone}`;
    el.setAttribute("role", tone === "alert" ? "alert" : "status");
    el.innerHTML = `<div>${html}</div><button type="button" class="toast__close" aria-label="Cerrar aviso">×</button>`;
    el.querySelector("button").addEventListener("click", () => dismissToast(el));
    box.appendChild(el);
    const live = [...box.children].filter((t) => !t.classList.contains("out"));
    live.slice(0, Math.max(0, live.length - TOAST_MAX)).forEach(dismissToast);
    el._t = setTimeout(() => dismissToast(el), TOAST_MS);
    placeToasts();
  }

  /* ------------------------------------------------------------------------
     Estado de la aplicación
     ------------------------------------------------------------------------ */
  const state = {
    events: [],
    counts: Object.fromEntries(ORDER.map((s) => [s, 0])),
    known: new Map(),     // id -> status (para detectar cambios)
    fresh: new Set(),     // ids recién llegados o con cambio de sello
    filter: null,
    lastSync: null,
    firstLoad: true,
    route: { view: "tablero" },
    detail: null,
    erpMode: null,
    simScenario: "missing_rfc",
    simCount: 1,
    console: [],
  };

  /* ------------------------------------------------------------------------
     Reloj y "última revisión"
     ------------------------------------------------------------------------ */
  function tickClock() {
    $("#clock").textContent = new Date().toLocaleTimeString("es-MX", { timeZone: TZ, hour12: false });
    if (state.lastSync) {
      const s = Math.max(0, Math.round((Date.now() - state.lastSync) / 1000));
      const ago = s < 2 ? "ahora mismo" : s < 120 ? `hace ${s} s` : `hace ${Math.round(s / 60)} min`;
      $("#last-sync").textContent = poll.stopped ? `en pausa · ${ago}` : ago;
    }
    // 5 minutos sin actividad: deja de consultar hasta que el usuario pulse "Actualizar"
    if (!poll.stopped && Date.now() - poll.lastActivity > IDLE_MS) stopPolling();
  }

  /* ------------------------------------------------------------------------
     Consulta periódica: cada 12 s, en pausa con la pestaña oculta y detenida
     tras 5 minutos sin actividad (se reanuda con el botón "Actualizar").
     ------------------------------------------------------------------------ */
  const poll = { timer: 0, stopped: false, lastActivity: Date.now() };

  function schedulePolling() {
    clearInterval(poll.timer); poll.timer = 0;
    if (!poll.stopped && document.visibilityState === "visible") poll.timer = setInterval(sync, POLL_MS);
  }
  function stopPolling() {
    poll.stopped = true;
    schedulePolling();
    $("#btn-refresh").hidden = false;
    document.body.classList.add("is-paused");
    toast("La sala dejó de actualizarse tras 5 minutos sin actividad. Pulsa <b>Actualizar</b> para seguir.", "info");
  }
  function resumePolling() {
    poll.stopped = false;
    poll.lastActivity = Date.now();
    $("#btn-refresh").hidden = true;
    document.body.classList.remove("is-paused");
    sync();
    schedulePolling();
  }
  function markActivity() { poll.lastActivity = Date.now(); }

  /* ------------------------------------------------------------------------
     Electrocardiograma
     ------------------------------------------------------------------------ */
  const ecg = { mode: null, width: 0 };

  function beat(x, w, y0, kind, amp) {
    const j = () => (kind === "normal" ? 0 : (Math.random() - 0.5) * 6);
    // temblor de línea base (ondas de fibrilación) en ritmos irregulares
    const tremor = (from, to) => {
      if (kind === "normal") return `L${X(to)},${y0}`;
      let seg = "";
      for (let f = from + 0.035; f < to; f += 0.035) seg += ` L${X(f)},${(y0 + (Math.random() - 0.5) * 7).toFixed(1)}`;
      return seg + ` L${X(to)},${y0}`;
    };
    const X = (f) => (x + f * w).toFixed(1);
    if (kind === "drop") { // pausa: no hay latido, solo temblor
      return tremor(0, 1);
    }
    if (kind === "pvc") { // extrasístole ventricular: ancha, deforme y profunda
      return `${tremor(0, .22)} L${X(.3)},${y0 + 26} L${X(.42)},${y0 - amp * 1.05} L${X(.56)},${y0 + 34} ` +
             `Q${X(.68)},${y0 + 20} ${X(.78)},${y0} ${tremor(.78, 1)}`;
    }
    if (kind === "irregular") { // complejo QRS sin onda P, con base temblorosa
      return `${tremor(0, .38)} L${X(.41)},${y0 + 5} L${X(.45)},${y0 - amp} L${X(.49)},${y0 + 15} L${X(.52)},${y0 + j()} ` +
             `${tremor(.52, 1)}`;
    }
    return `L${X(.16)},${y0} Q${X(.22)},${y0 - 8} ${X(.28)},${y0} L${X(.38)},${y0} ` +
           `L${X(.41)},${y0 + 5} L${X(.45)},${y0 - amp} L${X(.49)},${y0 + 15} L${X(.52)},${y0} ` +
           `L${X(.62)},${y0} Q${X(.72)},${y0 - 13} ${X(.82)},${y0} L${X(1)},${y0}`;
  }

  function renderECG(force) {
    const failing = state.counts.fallido + state.counts.en_dlq;
    const mode = failing > 0 ? "irregular" : "normal";
    const wrap = $("#ecg-wrap");
    const W = Math.max(600, Math.round(wrap.clientWidth));
    const H = wrap.clientHeight || 92;
    if (!force && mode === ecg.mode && W === ecg.width) return;
    ecg.mode = mode; ecg.width = W;

    const y0 = Math.round(H * 0.62);
    // anchos de latido que suman exactamente W, para que el ciclo empalme sin saltos
    const widths = [];
    let sum = 0;
    while (sum < W) {
      const w = mode === "normal" ? 118 : (Math.random() < .35 ? 40 + Math.random() * 35 : 90 + Math.random() * 120);
      widths.push(w); sum += w;
    }
    const k = W / sum;
    const kinds = widths.map((_, i) => {
      if (mode === "normal") return "normal";
      const r = Math.random();
      return r < .22 ? "pvc" : r < .34 ? "drop" : "irregular";
    });
    let d = `M0,${y0}`;
    for (const copy of [0, 1]) {
      let x = copy * W;
      widths.forEach((w, i) => {
        const amp = mode === "normal" ? H * 0.52 : H * (0.32 + Math.random() * 0.3);
        d += " " + beat(x, w * k, y0, kinds[i], amp);
        x += w * k;
      });
    }
    const svg = $("#ecg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    $(".ecg__line", svg).setAttribute("d", d);
    const track = $(".ecg__track", svg);
    const speed = mode === "normal" ? 142 : 235; // px/s
    track.style.setProperty("--ecg-width", W);
    track.style.setProperty("--ecg-duration", `${(W / speed).toFixed(2)}s`);
    // reinicia la animación para tomar los nuevos valores
    track.style.animation = "none"; void track.getBoundingClientRect(); track.style.animation = "";

    document.body.classList.toggle("is-arrhythmia", mode === "irregular");
    updateReadout();
  }

  function updateReadout() {
    const failing = state.counts.fallido + state.counts.en_dlq;
    const bpm = failing > 0 ? 118 + Math.round(Math.random() * 26) : 70 + Math.round(Math.random() * 4);
    $("#bpm").textContent = bpm;
    $("#rhythm").textContent = failing > 0
      ? `Arritmia: ${plural(failing, "paciente grave", "pacientes graves")}`
      : "Ritmo normal · sin fallas";
    $("#monitor-hint").textContent = failing > 0
      ? "Se aceleró: hay pedidos fallidos o en terapia intensiva (DLQ)."
      : "Late tranquilo cuando todo va bien; se acelera si hay pacientes graves.";
  }

  /* ------------------------------------------------------------------------
     Sincronización periódica
     ------------------------------------------------------------------------ */
  async function sync() {
    let data;
    try {
      data = await API.listEvents({ limit: 50 });
    } catch (err) {
      $("#last-sync").textContent = "sin conexión";
      return;
    }
    const events = data.items || [];
    const counts = Object.fromEntries(ORDER.map((s) => [s, 0]));
    const changes = [];
    state.fresh.clear();
    for (const ev of events) {
      counts[ev.status] = (counts[ev.status] || 0) + 1;
      const prev = state.known.get(ev.id);
      if (!state.firstLoad && prev !== ev.status) {
        state.fresh.add(ev.id);
        changes.push([ev, prev]);
      }
      state.known.set(ev.id, ev.status);
    }
    announce(changes);
    const bumped = ORDER.filter((s) => !state.firstLoad && counts[s] !== state.counts[s]);
    state.events = events;
    state.counts = counts;
    state.lastSync = Date.now();
    state.firstLoad = false;
    renderECG();
    updateReadout();
    tickClock();

    if (state.route.view === "tablero") renderBoard(bumped);
    if (state.route.view === "expediente" && !$("#rx-dialog").open) {
      const ev = events.find((e) => e.id === state.route.id);
      if (ev && state.detail && ev.status !== state.detail.status) loadDetail(state.route.id, true);
    }
  }

  /* Agrupa los cambios de una misma revisión: un aviso por tipo, no uno por paciente. */
  const ANNOUNCE = [
    // [tipo, condición, tono, texto para uno, texto para varios]
    ["en_dlq", (ev) => ev.status === "en_dlq", "alert",
      (ev, f) => `El paciente ${f} pasó a <b>terapia intensiva</b> <span class="mono">en_dlq</span> tras ${ev.attempts} intentos.`,
      (n) => `<b>${n} pacientes</b> pasaron a terapia intensiva <span class="mono">en_dlq</span>.`],
    ["fallido", (ev) => ev.status === "fallido", "alert",
      (ev, f) => `El paciente ${f} <b>necesita receta</b>: ${h((CATEGORY[ev.diagnosis_category] || "revisa su expediente").toLowerCase())}.`,
      (n) => `<b>${n} pacientes necesitan receta</b> <span class="mono">fallido</span>. Revisa la bitácora.`],
    ["firma", (ev, prev) => ev.status === "firma_invalida" && !prev, "alert",
      (ev, f) => `El paciente ${f} llegó <b>sin identificación</b>: su firma HMAC no coincide.`,
      (n) => `<b>${n} pacientes</b> llegaron sin identificación (firma HMAC inválida).`],
    ["alta", (ev) => ev.status === "entregado", "alta",
      (ev, f) => `El paciente ${f} <b>recibió el alta</b>.`,
      (n) => `<b>${n} pacientes recibieron el alta.</b>`],
    ["obs", (ev, prev) => ev.status === "reintentando" && prev === "en_cola", "info",
      (ev, f) => `El paciente ${f} quedó en observación: reintentamos solos.`,
      (n) => `<b>${n} pacientes</b> quedaron en observación: reintentamos solos.`],
  ];
  function announce(changes) {
    if (!changes.length) return;
    for (const [, test, tone, one, many] of ANNOUNCE) {
      const hit = changes.filter(([ev, prev]) => test(ev, prev));
      if (!hit.length) continue;
      toast(hit.length === 1 ? one(hit[0][0], `<b class="mono">${folio(hit[0][0].id)}</b>`) : many(hit.length), tone);
    }
  }

  /* ------------------------------------------------------------------------
     Vista: Sala de urgencias (tablero)
     ------------------------------------------------------------------------ */
  const Art = window.WebhookMedicArt;
  const HOW = [
    ["arrive", "", "Llega un pedido de la tienda", "La tienda lo manda firmado (HMAC) al webhook de WebhookMedic."],
    ["reject", "alert", "El ERP lo rechaza", "Porque le falta un dato, está caído o la firma no cuadra."],
    ["diagnose", "", "WebhookMedic lo diagnostica", "Primero con reglas y luego con IA (Nova Lite), que lo explica en palabras claras."],
    ["heal", "alta", "Reenvías la receta y recibe el alta", "Corriges el pedido con el parche sugerido y el ERP por fin lo registra."],
  ];

  function renderBoard(bumped = []) {
    const main = $("#main");
    if (!$(".view--board", main)) {
      main.innerHTML = `
        <div class="view view--board">
          <section class="band band--deep" aria-labelledby="how-title">
            <div class="band__inner">
              <h2 id="how-title" class="section-title">¿Cómo funciona? <small>El viaje de un pedido, en cuatro pasos</small></h2>
              <ol class="steps">${HOW.map(([ic, tone, t, d], i) => `
                <li class="step${tone ? ` step--${tone}` : ""}"><div class="step__icon">${Art.icon(ic)}</div>
                  <div><b><span class="n">0${i + 1}</span>${h(t)}</b><span>${h(d)}</span></div></li>`).join("")}
              </ol>
            </div>
          </section>
          <section class="band band--alert" id="alertbar" hidden aria-live="polite"></section>
          <section class="band" id="sala" aria-labelledby="sala-title">
            <div class="band__inner">
              <h2 id="sala-title" class="section-title">Censo de pacientes <small>Pedidos por estado, de los últimos 50 ingresos. Haz clic en una casilla para filtrar.</small></h2>
              <div class="census" role="group" aria-label="Pacientes por estado"></div>
              <div class="ward">
                <div class="card logcard">
                  <h2 class="section-title">Bitácora de ingresos <small>Se actualiza sola cada ${POLL_MS / 1000} segundos</small></h2>
                  <div class="filterbar" hidden></div>
                  <table class="log">
                    <thead><tr>
                      <th>Folio</th><th>Ingreso</th><th>Origen</th><th>Diagnóstico</th><th>Intentos</th><th>Sello · estado</th><th></th>
                    </tr></thead>
                    <tbody></tbody>
                  </table>
                </div>
                <aside class="card report" aria-labelledby="report-title"></aside>
              </div>
            </div>
          </section>
          <section class="band band--teal" aria-labelledby="legend-title">
            <div class="band__inner">
              <h2 id="legend-title" class="section-title">Cómo leer los sellos <small>Cada sello dice el nombre médico y, después del punto, el estado técnico real del pedido.</small></h2>
              <ul class="legend">${ORDER.map((s) => `<li>${stamp(s, { tilt: -2 })}<span>${h(STATUS[s].legend)}</span></li>`).join("")}</ul>
            </div>
          </section>
        </div>`;
      $(".census", main).addEventListener("click", (e) => {
        const cell = e.target.closest("[data-status]");
        if (!cell) return;
        state.filter = state.filter === cell.dataset.status ? null : cell.dataset.status;
        renderBoard();
      });
      $(".log tbody", main).addEventListener("click", (e) => {
        if (e.target.closest("a")) return;
        const row = e.target.closest("tr[data-id]");
        if (row) location.hash = `#/expediente/${row.dataset.id}`;
      });
      $(".log tbody", main).addEventListener("keydown", (e) => {
        const row = e.target.closest("tr[data-id]");
        if (row && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); location.hash = `#/expediente/${row.dataset.id}`; }
      });
      $(".filterbar", main).addEventListener("click", (e) => {
        if (e.target.matches("button")) { state.filter = null; renderBoard(); }
      });
      $("#alertbar", main).addEventListener("click", (e) => {
        const b = e.target.closest("[data-filter]");
        if (!b) return;
        state.filter = b.dataset.filter; renderBoard();
        $("#sala").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    }

    // Censo: nombre médico, estado técnico, número y una línea de pista
    $(".census", main).innerHTML = ORDER.map((s) => {
      const m = STATUS[s], n = state.counts[s] || 0;
      const tone = m.tone === "unknown" ? "alert" : m.tone;
      const hot = ALERT_TONES.includes(m.tone) && n > 0;
      return `<button type="button" class="census__cell census__cell--${tone}${hot ? " is-hot" : ""}" data-status="${s}" aria-pressed="${state.filter === s}">
          <span class="census__label">${h(m.census)}</span>
          <span class="census__code">${s}</span>
          <span class="census__num${bumped.includes(s) ? " bump" : ""}">${n}</span>
          <span class="census__hint">${h(m.hint)}</span>
        </button>`;
    }).join("");

    // Franja de alerta (rosa suave) solo cuando hay pacientes graves
    const c = state.counts;
    const grave = c.fallido + c.en_dlq + c.firma_invalida;
    const bar = $("#alertbar", main);
    bar.hidden = grave === 0;
    if (grave) {
      const worst = c.en_dlq ? "en_dlq" : c.fallido ? "fallido" : "firma_invalida";
      bar.innerHTML = `<div class="band__inner alertbar"><span class="alertbar__pulse" aria-hidden="true"></span>
        <p>${plural(grave, "paciente necesita", "pacientes necesitan")} atención.<span>Ábrelos desde la bitácora para ver su diagnóstico y su receta.</span></p>
        <button type="button" class="btn" data-filter="${worst}">Ver ${h(STATUS[worst].census.toLowerCase())} <span class="arrow">↓</span></button></div>`;
    }

    // Filtro
    const fb = $(".filterbar", main);
    fb.hidden = !state.filter;
    if (state.filter) fb.innerHTML = `Mostrando solo: ${stamp(state.filter, { tilt: 0 })} <button type="button">Quitar filtro ✕</button>`;

    // Bitácora
    const rows = state.events.filter((e) => !state.filter || e.status === state.filter);
    $(".log tbody", main).innerHTML = rows.length ? rows.map((ev) => {
      const isNew = state.fresh.has(ev.id);
      const alert = isAlert(ev.status);
      const dx = ev.status === "entregado" ? "Sano" :
                 ev.status === "en_cola" ? "En espera de revisión" :
                 CATEGORY[ev.diagnosis_category] || "En revisión";
      const sub = ev.replays ? `<small>${plural(ev.replays, "reenvío", "reenvíos")} con receta</small>` : "";
      const dots = [0, 1, 2].map((i) => `<i class="${i < (ev.attempts || 0) ? "on" : ""}"></i>`).join("");
      return `<tr data-id="${h(ev.id)}" tabindex="0" class="${isNew ? "is-new" : ""}${alert ? " is-alert" : ""}">
          <td class="log__folio">${folio(ev.id)}</td>
          <td class="log__time">${fmtTime(ev.received_at)}</td>
          <td>${h(ev.source)}</td>
          <td class="log__dx">${h(dx)}${sub}</td>
          <td><span class="attempts${alert ? " is-alert" : ""}" title="${ev.attempts || 0} de 3 intentos de entrega">${dots}</span></td>
          <td>${stamp(ev.status, { isNew })}</td>
          <td class="log__open">Abrir expediente →</td>
        </tr>`;
    }).join("") : `<tr><td colspan="7"><div class="empty">${state.filter
        ? `${Art.calm("Nadie por aquí")}<p>Ningún paciente en este estado.</p><small>Quita el filtro para ver toda la sala.</small>`
        : `${Art.calm("Todo en calma")}<p>La sala está vacía.</p><small>Manda un pedido de prueba desde el <a href="#/consultorio">consultorio</a>.</small>`}</div></td></tr>`;

    // Parte médico
    const rep = $(".report", main);
    rep.classList.toggle("is-alert", grave > 0);
    rep.classList.toggle("is-calm", grave === 0);
    rep.innerHTML = reportHTML();
  }

  function reportHTML() {
    const c = state.counts;
    const needCare = c.fallido + c.en_dlq + c.firma_invalida;
    let body;
    if (needCare === 0) {
      body = `<p class="report__body">Todo en calma. Los pedidos llegan sanos y el ERP los recibe sin problema: <strong>${plural(c.entregado, "paciente de alta", "pacientes de alta")}</strong> en este turno.${c.reintentando ? ` Hay ${plural(c.reintentando, "paciente", "pacientes")} en observación; se reintentan solos.` : ""}</p>`;
    } else {
      const freq = {};
      state.events.filter((e) => REPLAYABLE.includes(e.status)).forEach((e) => { freq[e.diagnosis_category] = (freq[e.diagnosis_category] || 0) + 1; });
      const top = Object.entries(freq).sort((a, b) => b[1] - a[1])[0];
      const lines = [];
      if (c.fallido) lines.push(`${c.fallido} ${c.fallido === 1 ? "necesita" : "necesitan"} receta`);
      if (c.en_dlq) lines.push(`${c.en_dlq} ${c.en_dlq === 1 ? "está" : "están"} en terapia intensiva`);
      if (c.firma_invalida) lines.push(`${c.firma_invalida} ${c.firma_invalida === 1 ? "llegó" : "llegaron"} sin identificación válida`);
      body = `<p class="report__body">Hay <strong>${plural(needCare, "paciente que necesita", "pacientes que necesitan")} atención</strong>: ${lines.join(", ").replace(/, ([^,]*)$/, " y $1")}.${top ? ` Lo más frecuente: <em>${h(CATEGORY[top[0]] || "sin clasificar").toLowerCase()}</em>.` : ""} Abre su expediente para ver la receta.</p>`;
    }
    return `<p class="eyebrow">Resumen del turno</p><h2 id="report-title" class="report__title">Parte médico</h2>
      ${body}
      <p class="report__sign">Elaborado con el motor de reglas y Amazon Nova Lite.</p>`;
  }

  /* ------------------------------------------------------------------------
     Parches y comparación de pedidos
     ------------------------------------------------------------------------ */
  const TODO = "COMPLETAR";

  function pointerParts(path) {
    return String(path || "").replace(/^\//, "").split("/").filter(Boolean).map((p) => (/^\d+$/.test(p) ? Number(p) : p));
  }

  function applyPatch(order, patch) {
    const out = JSON.parse(JSON.stringify(order ?? {}));
    for (const p of patch || []) {
      const parts = pointerParts(p.path);
      if (!parts.length) continue;
      let node = out;
      for (const key of parts.slice(0, -1)) {
        if (node[key] == null || typeof node[key] !== "object") node[key] = {};
        node = node[key];
      }
      const last = parts[parts.length - 1];
      if (p.op === "remove") { Array.isArray(node) ? node.splice(last, 1) : delete node[last]; continue; }
      if (p.path === "/total" && Array.isArray(out.items)) {
        node[last] = Math.round(out.items.reduce((s, i) => s + (i.qty || 0) * (i.price || 0), 0) * 100) / 100;
        continue;
      }
      node[last] = `${TODO}: ${p.value_hint || "valor correcto"}`;
    }
    return out;
  }

  function lineDiff(a, b) {
    const A = a.split("\n"), B = b.split("\n");
    const key = (s) => s.replace(/,\s*$/, "");
    const n = A.length, m = B.length;
    const L = Array.from({ length: n + 1 }, () => new Int16Array(m + 1));
    for (let i = n - 1; i >= 0; i--)
      for (let j = m - 1; j >= 0; j--)
        L[i][j] = key(A[i]) === key(B[j]) ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    const ops = [];
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (key(A[i]) === key(B[j])) { ops.push(["eq", i++, j++]); }
      else if (L[i + 1][j] >= L[i][j + 1]) ops.push(["del", i++, null]);
      else ops.push(["add", null, j++]);
    }
    while (i < n) ops.push(["del", i++, null]);
    while (j < m) ops.push(["add", null, j++]);

    // agrupa bloques del/add consecutivos como "cambio" alineado
    const rows = [];
    for (let k = 0; k < ops.length;) {
      if (ops[k][0] === "eq") { rows.push({ l: [ops[k][1], "eq"], r: [ops[k][2], "eq"] }); k++; continue; }
      const dels = [], adds = [];
      while (k < ops.length && ops[k][0] !== "eq") { (ops[k][0] === "del" ? dels : adds).push(ops[k]); k++; }
      const len = Math.max(dels.length, adds.length);
      for (let t = 0; t < len; t++) {
        const paired = dels[t] && adds[t];
        rows.push({
          l: dels[t] ? [dels[t][1], paired ? "chg" : "del"] : null,
          r: adds[t] ? [adds[t][2], paired ? "chg" : "add"] : null,
        });
      }
    }
    return { A, B, rows };
  }

  function diffHTML(left, right, opts) {
    const a = JSON.stringify(left, null, 2), b = JSON.stringify(right, null, 2);
    const { A, B, rows } = lineDiff(a, b);
    const mark = { eq: " ", add: "+", chg: "~", del: "−" };
    const code = (s) => h(s).replace(new RegExp(`(&quot;${TODO}:[^&]*&quot;)`), '<span class="todo">$1</span>');
    const col = (side) => rows.map((row) => {
      const c = row[side], lines = side === "l" ? A : B;
      if (!c) return `<div class="diff__line pad"><span class="ln"></span><span class="mk"></span><span class="code"></span></div>`;
      return `<div class="diff__line ${c[1]}"><span class="ln">${c[0] + 1}</span><span class="mk">${mark[c[1]]}</span><span class="code">${code(lines[c[0]])}</span></div>`;
    }).join("");
    const changed = rows.filter((r) => !(r.l && r.r && r.l[1] === "eq")).length;
    return `<div class="diff">
        <div class="diff__head"><div>${h(opts.leftTitle)}<small>${h(opts.leftNote || "")}</small></div><div>${h(opts.rightTitle)}<small>${h(opts.rightNote || "")}</small></div></div>
        <div class="diff__body"><div class="diff__col">${col("l")}</div><div class="diff__col">${col("r")}</div></div>
        <div class="diff__legend"><span class="l-add">Agregado</span><span class="l-chg">Cambiado</span><span class="l-del">Eliminado</span><span class="mono">${plural(changed, "renglón distinto", "renglones distintos")}</span></div>
      </div>`;
  }

  /* ------------------------------------------------------------------------
     Vista: Expediente
     ------------------------------------------------------------------------ */
  async function loadDetail(id, quiet) {
    try {
      state.detail = await API.getEvent(id);
    } catch (err) {
      $("#main").innerHTML = `<section class="view page"><a class="back" href="#/tablero">← Volver a la sala</a>
        <div class="card empty">${window.WebhookMedicArt.calm("¿Y este paciente?")}<p>No encontramos el expediente <span class="mono">${h(folio(id))}</span>.</p><small>Puede que ya haya expirado: se guardan 30 días.</small></div></section>`;
      return;
    }
    renderDetail(quiet);
  }

  function prescription(ev) {
    const dx = ev.diagnosis || {};
    const rules = dx.rules || null;
    const ai = dx.ai || null;
    const steps = (ai && ai.fix_steps && ai.fix_steps.length ? ai.fix_steps : rules?.actions) || [];
    const patch = (ai && ai.suggested_patch && ai.suggested_patch.length ? ai.suggested_patch : rules?.patch) || [];
    return { rules, ai, steps, patch, cacheHit: !!dx.ai_cache_hit, aiError: dx.ai_error };
  }

  function renderDetail(quiet) {
    const ev = state.detail;
    const order = parseJSON(ev.body);
    const original = ev.original_body ? parseJSON(ev.original_body) : null;
    const { rules, ai, steps, patch, cacheHit } = prescription(ev);
    const m = STATUS[ev.status] || {};
    const canReplay = REPLAYABLE.includes(ev.status);
    const err = ev.last_error || null;
    const erpResp = parseJSON(ev.erp_response || "null");

    // Textos de la nota médica
    let motivo, dxText, causa;
    if (ev.status === "entregado") {
      motivo = ev.replays
        ? (rules ? `${rules.explanation} Se le aplicó la receta y el ERP lo recibió sin problema.` : "Llegó enfermo, se le aplicó la receta y el ERP lo recibió sin problema.")
        : "Llegó sano: el ERP lo registró a la primera.";
      dxText = erpResp?.erp_id ? `Alta médica. El ERP lo registró con el folio ${erpResp.erp_id}.` : "Alta médica.";
    } else if (!rules) {
      motivo = "Recién llegado. Todavía no pasa a revisión con el ERP.";
      dxText = "Sin diagnóstico por ahora: esperando su turno.";
    } else {
      motivo = rules.explanation;
      dxText = ai?.plain_explanation || rules.explanation;
      causa = ai?.probable_cause || null;
    }

    const name = order?.customer?.name;
    const title = order?.order_id ? `Pedido <span class="mono">${h(order.order_id)}</span>` : `Paciente <span class="mono">${h(folio(ev.id))}</span>`;

    // Comparación
    let compare = "";
    // nota junto al título: qué significa la comparación para este paciente
    let compareNote = "original contra corregido";
    if (original && order) {
      compare = diffHTML(original, order, { leftTitle: "Antes de la receta", leftNote: "como llegó de la tienda", rightTitle: "Con la receta aplicada", rightNote: "lo que recibió el ERP" });
    } else if (order && canReplay && patch.length) {
      compareNote = "Estos son los datos que faltan: complétalos y reenvía.";
      compare = diffHTML(order, applyPatch(order, patch), { leftTitle: "Pedido recibido", leftNote: "tal como llegó", rightTitle: "Propuesta de receta", rightNote: "sin aplicar todavía" });
    } else if (order) {
      if (canReplay && ev.status !== "firma_invalida") compareNote = "El ERP estaba caído: el pedido está bien y se reenvía igual.";
      compare = diffHTML(order, order, { leftTitle: "Pedido recibido", leftNote: "", rightTitle: "Sin cambios propuestos", rightNote: canReplay ? "se reenvía tal cual" : "" });
    } else if (ev.body) {
      compare = `<div class="diff"><div class="diff__head"><div>Contenido recibido<small>no es JSON válido</small></div><div></div></div><pre class="patch">${h(ev.body)}</pre></div>`;
    }

    const opLabel = { add: "agregar", replace: "cambiar", remove: "quitar" };
    const patchHTML = patch.length ? `<div class="patch" aria-label="Parche sugerido">${patch.map((p) =>
      `<div><span class="op-${h(p.op)}">${h(opLabel[p.op] || p.op)}</span> ${h(p.path)}${p.value_hint ? ` <span style="color:var(--ink-faint)">— ${h(p.value_hint)}</span>` : ""}</div>`).join("")}</div>` : "";

    let signature = "";
    if (rules) {
      signature = `<div class="signature">
          <span>Diagnóstico por reglas: <b class="mono">${h(rules.rule)}</b></span>
          ${ai ? `<span>Explicación y receta: <span class="sig-line">Nova Lite</span></span>` : `<span>Sin Nova Lite: <b>${ev.status === "firma_invalida" ? "las firmas inválidas solo se diagnostican con reglas" : "se usó solo el motor de reglas"}</b></span>`}
          ${ai && cacheHit ? `<span class="stamp stamp--muted" style="--tilt:-1deg">Del archivo clínico</span>` : ""}
          ${ai && ai.rules_enforced && ai.rules_enforced.length ? `<span>Se ajustó para no contradecir a las reglas (${h(ai.rules_enforced.join(", "))})</span>` : ""}
        </div>`;
    }

    const history = (ev.history || []).slice().reverse();
    const main = $("#main");
    main.innerHTML = `
      <section class="view view--chart page"${quiet ? ' style="animation:none"' : ""}>
        <a class="back" href="#/tablero">← Volver a la sala</a>
        <header class="chart-head ${m.tone === "alta" ? "is-alta" : isAlert(ev.status) ? "is-alert" : "is-wait"}">
          <div>
            <p class="eyebrow">Expediente clínico · folio ${h(folio(ev.id))}</p>
            <h2>${title}</h2>
            <p class="chart-head__meta">${name ? `Cliente: ${h(name)} · ` : ""}Origen <span class="mono">${h(ev.source)}</span> · ingresó <span class="mono">${fmtTime(ev.received_at, true)}</span></p>
          </div>
          <div>${stamp(ev.status, { big: true, isNew: !quiet })}</div>
        </header>

        <div class="chart">
          <div>
            <div class="note">
              <h3 class="section-title"><span class="num">01</span> Motivo de consulta</h3>
              <p>${h(motivo)}</p>
            </div>
            <div class="note">
              <h3 class="section-title"><span class="num">02</span> Diagnóstico</h3>
              <p class="lead">${h(dxText)}</p>
            </div>
            ${causa ? `<div class="note">
              <h3 class="section-title"><span class="num">03</span> Causa probable</h3>
              <p class="plain">${h(causa)}</p>
            </div>` : ""}
            ${steps.length && ev.status !== "entregado" ? `
            <h3 class="section-title"><span class="num">${causa ? "04" : "03"}</span> Receta</h3>
            <div class="rx-block">
              <span class="rx-mark" aria-hidden="true">R<sub>x</sub></span>
              <ol class="rx-steps">${steps.map((s) => `<li>${h(s)}</li>`).join("")}</ol>
              ${patchHTML}
            </div>` : ""}
            ${signature}
            <div class="actions">
              ${ev.status === "entregado"
                ? `${stamp("entregado", { tilt: -3 })}<span class="actions__note">Alta firmada: el ERP confirmó el pedido. No necesita nada más.</span>`
                : `<button class="btn" id="btn-replay" ${canReplay ? "" : "disabled"}>Reenviar con receta <span class="arrow">→</span></button>
              <span class="actions__note">${canReplay ? (ev.status === "firma_invalida" ? "Al reenviar confirmas que el pedido es legítimo aunque su firma no lo fuera." : "Revisa la receta antes de aplicarla.") : "Está en proceso: espera a que el ERP responda."}</span>`}
            </div>
          </div>

          <aside>
            <div class="vitals">
              <h3>Signos vitales</h3>
              <dl>
                <div><dt>Estado</dt><dd>${h(m.stamp || ev.status)} · <span class="mono">${h(ev.status)}</span></dd></div>
                <div><dt>Intentos</dt><dd class="mono">${ev.attempts ?? 0} de 3</dd></div>
                <div><dt>Reenvíos</dt><dd class="mono">${ev.replays ?? 0}</dd></div>
                <div><dt>Respuesta ERP</dt><dd class="mono ${err && ev.status !== "entregado" ? "alert" : ""}">${ev.status === "entregado" ? `201 · ${h(erpResp?.erp_id || "registrado")}` : err ? (err.status_code ? `HTTP ${err.status_code}` : h(err.error || "—")) : "—"}</dd></div>
                <div><dt>Firma HMAC</dt><dd class="${ev.signature_valid === false ? "alert" : ""}">${ev.signature_valid === false ? `Rechazada · <span class="mono">${h(ev.signature_error || "")}</span>` : "Válida"}</dd></div>
                <div><dt>Categoría</dt><dd>${h(CATEGORY[rules?.category] || (ev.status === "entregado" ? "Sano" : "—"))}</dd></div>
              </dl>
            </div>
            <div class="timeline">
              <h3>Evolución</h3>
              <ol>${history.map((x) => {
                const tone = STATUS[x.status]?.tone;
                return `<li class="${isAlert(x.status) ? "alert" : tone === "alta" ? "alta" : ""}"><time>${fmtTime(x.ts, true)}</time>${h(STATUS[x.status]?.stamp || x.status)} <span class="mono" style="color:var(--ink-faint)">· ${h(x.status)}</span><div class="detail mono">${h(x.detail || "")}</div></li>`;
              }).join("")}</ol>
            </div>
          </aside>
        </div>

        <h3 class="section-title" style="margin-top:8px">Comparación del pedido <small>${h(compareNote)}</small></h3>
        ${compare}
      </section>`;

    const btn = $("#btn-replay");
    if (btn && canReplay) btn.addEventListener("click", () => openRx(ev));
    if (state.route.openRx && canReplay && !quiet) { state.route.openRx = false; openRx(ev); }
  }

  /* ------------------------------------------------------------------------
     Recetario: editor del body corregido + reenvío
     ------------------------------------------------------------------------ */
  function openRx(ev) {
    const dlg = $("#rx-dialog");
    const order = parseJSON(ev.body);
    const { patch } = prescription(ev);
    const proposal = order ? applyPatch(order, patch) : null;
    const initial = proposal ? JSON.stringify(proposal, null, 2) : ev.body || "";
    const noChanges = !patch.length;

    dlg.innerHTML = `
      <form method="dialog" class="rx__form">
        <div class="rx__head">
          <div>
            <p class="eyebrow">Receta para el folio ${h(folio(ev.id))}</p>
            <h2 id="rx-title">Aplicar receta y reenviar</h2>
            <p>${noChanges ? "Este pedido no necesita cambios: se reenvía tal cual cuando el ERP esté sano." : `Precargamos la receta sugerida. Reemplaza lo marcado con <b class="mono">${TODO}</b> por el dato real.`}</p>
          </div>
          <button class="rx__close" value="cancel" aria-label="Cerrar">×</button>
        </div>
        <div class="rx__body">
          <div class="rx__editor">
            <label for="rx-text">Pedido corregido (JSON)</label>
            <textarea id="rx-text" spellcheck="false" autocomplete="off">${h(initial)}</textarea>
            <div class="rx__status" id="rx-status" role="status"></div>
          </div>
          <div class="rx__preview">
            <p class="eyebrow">Así cambia el pedido</p>
            <div id="rx-diff"></div>
          </div>
        </div>
        <div class="rx__foot">
          <p>Se llama a <span class="mono">POST /events/${h(folio(ev.id))}…/replay</span> y el paciente vuelve a la sala de espera.</p>
          <div style="display:flex;gap:10px">
            <button class="btn btn--ghost" value="cancel">Cancelar</button>
            <button class="btn" id="rx-send" value="send">Aplicar receta y reenviar <span class="arrow">→</span></button>
          </div>
        </div>
      </form>`;

    const ta = $("#rx-text", dlg), status = $("#rx-status", dlg), send = $("#rx-send", dlg);
    let parsed = null;
    const validate = () => {
      const text = ta.value;
      parsed = parseJSON(text);
      if (parsed === null || typeof parsed !== "object") {
        status.className = "rx__status err"; status.textContent = "El JSON no es válido todavía: revisa comas, comillas y llaves.";
        send.disabled = true; $("#rx-diff", dlg).innerHTML = ""; return;
      }
      const todos = (text.match(new RegExp(TODO, "g")) || []).length;
      if (todos) {
        status.className = "rx__status err";
        status.textContent = `Te ${todos === 1 ? "falta completar 1 campo marcado" : `faltan completar ${todos} campos marcados`} con ${TODO}.`;
        send.disabled = true;
      } else {
        status.className = "rx__status ok"; status.textContent = "Receta lista para aplicarse."; send.disabled = false;
      }
      if (order) $("#rx-diff", dlg).innerHTML = diffHTML(order, parsed, { leftTitle: "Recibido", rightTitle: "Corregido" });
    };
    ta.addEventListener("input", validate);
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Tab") { e.preventDefault(); const s = ta.selectionStart; ta.setRangeText("  ", s, ta.selectionEnd, "end"); validate(); }
    });
    validate();

    send.addEventListener("click", async (e) => {
      e.preventDefault();
      if (send.disabled) return;
      send.classList.add("is-busy"); send.textContent = "Reenviando…";
      try {
        const unchanged = order && JSON.stringify(parsed) === JSON.stringify(order);
        await API.replay(ev.id, unchanged ? undefined : parsed);
        dlg.close();
        toast(`Reenviamos el folio <b class="mono">${folio(ev.id)}</b>. Vuelve a la sala de espera; te avisamos cuando reciba el alta.`);
        await loadDetail(ev.id, true);
        sync();
        pollDetailUntilSettled(ev.id);
      } catch (err) {
        send.classList.remove("is-busy"); send.innerHTML = 'Aplicar receta y reenviar <span class="arrow">→</span>';
        status.className = "rx__status err"; status.textContent = `No se pudo reenviar: ${err.message || err}`;
      }
    });

    dlg.showModal();
    // enfoca el primer COMPLETAR para que el operador solo escriba el dato
    const idx = ta.value.indexOf(TODO);
    setTimeout(() => { ta.focus(); if (idx >= 0) ta.setSelectionRange(idx, ta.value.indexOf('"', idx)); }, 60); // solo el texto entre comillas
  }

  async function pollDetailUntilSettled(id) {
    for (let i = 0; i < 20; i++) {
      await sleep(2000);
      if (state.route.view !== "expediente" || state.route.id !== id) return;
      const prev = state.detail?.status;
      await loadDetail(id, true);
      if (state.detail && state.detail.status !== prev) sync();
      if (state.detail && !["en_cola", "reintentando"].includes(state.detail.status)) return;
    }
  }

  /* ------------------------------------------------------------------------
     Vista: Consultorio de pruebas (simulador)
     ------------------------------------------------------------------------ */
  let labSeq = 0;
  async function renderLab() {
    const seq = ++labSeq;
    const main = $("#main");
    main.innerHTML = `<section class="view view--lab page"><p class="muted" role="status">Preparando el consultorio…</p></section>`;
    // se relee siempre: el modo pudo haber vencido (vuelve solo a "ok" a los 10 minutos)
    try { const m = await API.getErpMode(); state.erpMode = m.mode; state.erpExpires = m.expires_at || null; }
    catch { state.erpMode = state.erpMode || "ok"; }
    // si mientras tanto el usuario se fue a otra vista (o volvió a entrar), esta carga ya no aplica
    if (seq !== labSeq || state.route.view !== "consultorio") return;
    main.innerHTML = `
      <section class="view view--lab page">
        <h2 class="section-title">Elige el pedido, elige el ERP y envía <small>Después sigue al paciente en la sala de urgencias.</small></h2>
        <div class="lab">
          <fieldset class="choices" id="sc">
            <legend>1 · ¿Cómo llega el pedido?<small>Escenario de la tienda · a la derecha, el sello que esperamos</small></legend>
            ${SCENARIOS.map(([id, name, desc, expect]) => `
              <label class="choice"><input type="radio" name="scenario" value="${id}" ${state.simScenario === id ? "checked" : ""}>
                <div><b>${h(name)}</b><span>${h(desc)}</span></div>
                <span class="expect ${expect ? (isAlert(expect) ? "alert" : "alta") : ""}" title="Resultado esperado">${expect
                  ? `<b>${h(STATUS[expect].stamp)}</b>${h(expect)}` : `<b>Depende del ERP</b>entregado o fallido`}</span></label>`).join("")}
          </fieldset>
          <fieldset class="choices" id="erp">
            <legend>2 · ¿Cómo está el ERP?<small>Se aplica al momento · tarda unos 10 s en notarse</small></legend>
            ${ERP_MODES.map(([id, name, desc, tone]) => `
              <label class="choice"><input type="radio" name="erp" value="${id}" ${state.erpMode === id ? "checked" : ""}>
                <div><b>${h(name)}</b><span>${h(desc)}</span></div><span class="expect ${tone}">${id === "ok" ? "<b>Sano</b>" : ""}</span></label>`).join("")}
          </fieldset>
          <aside class="card dispatch">
            <h3>3 · Enviar a urgencias</h3>
            <p>La tienda firma el pedido y lo manda a <span class="mono">POST /webhook/tienda</span>.</p>
            <div class="row"><span>Pedidos a enviar</span>
              <span class="counter"><button type="button" data-d="-1" aria-label="Menos">−</button><output id="sim-count">${state.simCount}</output><button type="button" data-d="1" aria-label="Más">+</button></span>
            </div>
            <button class="btn" id="sim-send">Enviar pedido de prueba <span class="arrow">→</span></button>
            <p class="erp-now">ERP ahora: <b id="erp-now" class="${state.erpMode === "ok" ? "" : "alert"}">${h(ERP_MODES.find((m) => m[0] === state.erpMode)?.[1] || state.erpMode)}</b>
              <span id="erp-expiry" class="erp-expiry">${erpExpiryText()}</span></p>
            <div class="console" id="console" aria-live="polite">${state.console.join("")}</div>
          </aside>
        </div>
      </section>`;

    $("#sc", main).addEventListener("change", (e) => { state.simScenario = e.target.value; });
    $("#erp", main).addEventListener("change", async (e) => {
      const mode = e.target.value;
      const label = ERP_MODES.find((m) => m[0] === mode)?.[1] || mode;
      try {
        const res = await API.setErpMode(mode);
        state.erpMode = mode;
        state.erpExpires = res && res.expires_at ? res.expires_at : null;
        const now = $("#erp-now"); now.textContent = label; now.className = mode === "ok" ? "" : "alert";
        $("#erp-expiry").textContent = erpExpiryText();
        log(`ERP cambiado a <b>${h(label)}</b>`, mode === "ok" ? "ok" : "alert");
        toast(`El ERP ahora está: <b>${h(label)}</b>.`, mode === "ok" ? "alta" : "alert");
      } catch (err) {
        toast(`No se pudo cambiar el ERP: ${h(err.message || err)}`, "alert");
      }
    });
    $(".counter", main).addEventListener("click", (e) => {
      const d = Number(e.target.dataset.d || 0);
      state.simCount = Math.min(5, Math.max(1, state.simCount + d));
      $("#sim-count").textContent = state.simCount;
    });
    $("#sim-send", main).addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.classList.add("is-busy");
      try {
        const res = await API.simulate({ scenario: state.simScenario, count: state.simCount });
        for (const r of res.results) {
          const st = r.response?.status;
          const tone = st === "firma_invalida" ? "alert" : "ok";
          log(`${h(r.order_id)} → HTTP ${r.http} · ${h(STATUS[st]?.census || st)} · <a href="#/expediente/${h(r.response?.id)}">expediente ${h(folio(r.response?.id))}</a>`, tone);
        }
        sync();
      } catch (err) {
        log(`Error al enviar: ${h(err.message || err)}`, "alert");
      } finally {
        btn.classList.remove("is-busy");
      }
    });
  }

  function erpExpiryText() {
    if (state.erpMode === "ok" || !state.erpExpires) return "";
    return `Vuelve solo a «Sano» a las ${fmtTime(state.erpExpires * 1000)}.`;
  }

  function log(html, tone = "") {
    state.console.unshift(`<div class="${tone}"><span class="t">${fmtTime(Date.now())}</span>${html}</div>`);
    state.console = state.console.slice(0, 30);
    const c = $("#console");
    if (c) c.innerHTML = state.console.join("");
  }

  /* ------------------------------------------------------------------------
     Navegación
     ------------------------------------------------------------------------ */
  function route() {
    const parts = location.hash.replace(/^#\/?/, "").split("/");
    const view = parts[0] || "tablero";
    if (view === "expediente" && parts[1]) state.route = { view, id: parts[1], openRx: parts[2] === "receta" };
    else if (view === "consultorio") state.route = { view };
    else state.route = { view: "tablero" };

    document.querySelectorAll(".tabs a").forEach((a) => {
      const active = a.dataset.tab === state.route.view || (state.route.view === "expediente" && a.dataset.tab === "tablero");
      a.toggleAttribute("aria-current", false);
      if (active) a.setAttribute("aria-current", "page");
    });
    setHero(state.route.view);

    const main = $("#main");
    if ($("#rx-dialog").open) $("#rx-dialog").close();
    main.innerHTML = "";
    labSeq++;  // invalida cualquier carga del consultorio en curso
    window.scrollTo({ top: 0 });
    if (state.route.view === "tablero") renderBoard();
    else if (state.route.view === "consultorio") renderLab();
    else { state.detail = null; loadDetail(state.route.id); }
  }

  /* ------------------------------------------------------------------------
     Hero según la vista
     ------------------------------------------------------------------------ */
  const HERO = {
    tablero: {
      kicker: "Sala de urgencias de integraciones",
      title: "Cuando un pedido falla, WebhookMedic dice <em>por qué</em> y lo cura.",
      lede: "Recibe los pedidos de tu tienda, detecta cuando el ERP los rechaza, explica la causa en palabras claras y te deja reenviar el pedido corregido.",
    },
    expediente: {
      kicker: "Sala de urgencias · expediente",
      title: "Expediente clínico",
      lede: "Qué le pasó a este pedido, por qué falló y cuál es la receta para que el ERP lo acepte.",
    },
    consultorio: {
      kicker: "Consultorio de pruebas",
      title: "Provoca una falla y mira cómo reacciona",
      lede: "Elige cómo llega el pedido y cómo se porta el ERP. Todo es sintético: una tienda y un ERP simulados.",
    },
  };
  function setHero(view) {
    const c = HERO[view] || HERO.tablero;
    const hero = $("#hero");
    hero.classList.toggle("hero--compact", view !== "tablero");
    $("#hero-kicker").textContent = c.kicker;
    $("#hero-title").innerHTML = c.title;
    $("#hero-lede").textContent = c.lede;
    const art = $("#hero-art");
    if (view === "tablero" && !art.firstChild) art.innerHTML = window.WebhookMedicArt.hero();
  }

  /* ------------------------------------------------------------------------
     Glosario
     ------------------------------------------------------------------------ */
  const GLOSSARY = [
    ["Webhook", "", "Un aviso automático que un sistema le manda a otro cuando pasa algo. Aquí: la tienda avisa <em>“llegó un pedido nuevo”</em> y nos manda sus datos."],
    ["Firma HMAC", "firma_invalida", "Un sello secreto que la tienda calcula con una clave que solo ella y nosotros conocemos. Si la firma no coincide, el pedido pudo ser falsificado o alterado: lo llamamos <em>sin identificación</em>."],
    ["ERP", "", "El sistema administrativo de la empresa: registra pedidos, factura e inventaría. Es quien recibe los pedidos de la tienda… o los rechaza."],
    ["DLQ", "en_dlq", "<em>Dead-letter queue</em>, la cola de mensajes fallidos. Cuando un pedido agota sus 3 intentos se guarda ahí para no perderlo. En la sala es <em>terapia intensiva</em>."],
    ["Replay", "", "Reenviar un pedido que falló, tal cual o con la corrección aplicada. Aquí se llama <em>aplicar la receta</em>."],
    ["Schema drift", "", "Cuando un sistema cambia el formato que espera sin avisar. Ejemplo: el ERP empieza a exigir el RFC y los pedidos de siempre ahora fallan."],
  ];
  function openGlossary() {
    const dlg = $("#glossary");
    if (!dlg.firstChild) {
      dlg.innerHTML = `<div class="glossary__head"><div><p class="eyebrow" style="color:#BFE3DC">Glosario</p>
          <h2 id="glossary-title">Palabras clave, sin tecnicismos</h2><p>Lo mínimo para entender la sala de urgencias.</p></div>
          <button type="button" class="glossary__close" aria-label="Cerrar glosario">×</button></div>
        <dl>${GLOSSARY.map(([t, code, d]) => `<div><dt>${h(t)}${code ? `<span class="mono">${code}</span>` : ""}</dt><dd>${d}</dd></div>`).join("")}</dl>`;
      $(".glossary__close", dlg).addEventListener("click", () => dlg.close());
      dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    }
    dlg.showModal();
  }

  /* ------------------------------------------------------------------------
     Recorrido guiado (4 pasos). Se ofrece en la primera visita.
     ------------------------------------------------------------------------ */
  const TOUR_KEY = "wm_recorrido_visto";
  const TOUR = [
    ["#monitor", "El pulso del sistema", "Esta línea late tranquila cuando todo va bien. Si hay pedidos fallidos o en terapia intensiva (DLQ), se vuelve irregular y se acelera."],
    [".census", "El censo de pacientes", "Cada casilla cuenta pedidos por estado: arriba el nombre médico y abajo el estado técnico real. Haz clic en una para filtrar la bitácora."],
    [".logcard", "La bitácora", "Cada renglón es un pedido. Ábrelo para ver su expediente: el diagnóstico, la explicación con IA y la receta para reenviarlo."],
    ["#tab-consultorio", "El consultorio de pruebas", "Aquí provocas fallas a propósito: pedidos sin RFC, firmas falsas o un ERP caído. Ideal para ver todo el ciclo en vivo."],
  ];
  const tour = { i: -1, onKey: null, onMove: null };

  function seenTour() { try { localStorage.setItem(TOUR_KEY, "1"); } catch { /* modo privado */ } }
  function offerTour() {
    let seen = false;
    try { seen = localStorage.getItem(TOUR_KEY) === "1"; } catch { /* modo privado */ }
    if (seen) return;
    const card = document.createElement("aside");
    card.className = "invite";
    card.setAttribute("aria-label", "Invitación al recorrido");
    card.innerHTML = `<h3>¿Primera vez en la sala?</h3><p>Te enseñamos lo importante en 4 pasos cortos. Puedes volver a verlo con el botón “Recorrido”.</p>
      <div><button type="button" class="btn btn--teal" data-a="go">Hacer el recorrido</button><button type="button" class="btn btn--ghost" data-a="no">Ahora no</button></div>`;
    card.addEventListener("click", (e) => {
      const a = e.target.closest("[data-a]")?.dataset.a;
      if (!a) return;
      seenTour(); card.remove();
      if (a === "go") startTour(0);
    });
    document.body.appendChild(card);
  }

  function startTour(step = 0) {
    seenTour();
    document.querySelector(".invite")?.remove();
    if (state.route.view !== "tablero") {
      location.hash = "#/tablero";
      setTimeout(() => startTour(step), 120);
      return;
    }
    const root = $("#tour");
    root.hidden = false;
    root.innerHTML = `<div class="tour__spot"></div>
      <div class="tour__card" role="dialog" aria-modal="true" aria-labelledby="tour-title">
        <p class="tour__step"></p><h3 id="tour-title"></h3><p class="tour__text"></p>
        <div class="tour__nav"><div class="tour__dots">${TOUR.map(() => "<i></i>").join("")}</div>
          <div style="display:flex;gap:8px;align-items:center"><button type="button" class="tour__skip" data-t="close">Cerrar</button>
          <button type="button" class="btn btn--ghost" data-t="prev">Anterior</button>
          <button type="button" class="btn btn--teal" data-t="next">Siguiente</button></div></div>
      </div>`;
    root.addEventListener("click", (e) => {
      const t = e.target.closest("[data-t]")?.dataset.t;
      if (t === "close") endTour();
      else if (t === "prev") showStep(tour.i - 1);
      else if (t === "next") tour.i >= TOUR.length - 1 ? endTour() : showStep(tour.i + 1);
    });
    tour.onKey = (e) => {
      if (e.key === "Escape") endTour();
      else if (e.key === "ArrowRight") tour.i < TOUR.length - 1 && showStep(tour.i + 1);
      else if (e.key === "ArrowLeft") tour.i > 0 && showStep(tour.i - 1);
    };
    tour.onMove = () => placeStep();
    document.addEventListener("keydown", tour.onKey);
    window.addEventListener("resize", tour.onMove);
    window.addEventListener("scroll", tour.onMove, { passive: true });
    showStep(step);
  }

  function showStep(i) {
    tour.i = Math.max(0, Math.min(TOUR.length - 1, i));
    const [sel, title, text] = TOUR[tour.i];
    const root = $("#tour");
    $(".tour__step", root).textContent = `Paso ${tour.i + 1} de ${TOUR.length}`;
    $("#tour-title").textContent = title;
    $(".tour__text", root).textContent = text;
    root.querySelectorAll(".tour__dots i").forEach((d, k) => d.classList.toggle("on", k === tour.i));
    $('[data-t="prev"]', root).disabled = tour.i === 0;
    $('[data-t="next"]', root).textContent = tour.i === TOUR.length - 1 ? "Terminar" : "Siguiente";
    const target = $(sel);
    if (target) {
      const r = target.getBoundingClientRect();
      if (r.top < 70 || r.bottom > innerHeight - 40) {
        const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
        window.scrollTo({ top: Math.max(0, scrollY + r.top - Math.max(80, (innerHeight - Math.min(r.height, innerHeight * .5)) / 3)), behavior: reduce ? "instant" : "smooth" });
      }
    }
    placeStep();
    // reubica cuando termine el desplazamiento suave
    [120, 350, 700].forEach((ms) => setTimeout(placeStep, ms));
    $('[data-t="next"]', root).focus({ preventScroll: true });
  }

  function placeStep() {
    if (tour.i < 0) return;
    const root = $("#tour");
    const target = $(TOUR[tour.i][0]);
    const spot = $(".tour__spot", root), card = $(".tour__card", root);
    if (!target) return;
    const pad = 8;
    const r = target.getBoundingClientRect();
    const cw = card.offsetWidth, ch = card.offsetHeight;
    // si el elemento es muy alto, se resalta solo su parte de arriba para que la tarjeta quepa debajo
    const room = innerHeight - r.top - pad - 16 - ch - 12;
    const height = Math.min(r.height, room >= 140 ? room : innerHeight * .55);
    Object.assign(spot.style, { left: `${r.left - pad}px`, top: `${r.top - pad}px`, width: `${r.width + pad * 2}px`, height: `${height + pad * 2}px` });
    let top = r.top + height + pad + 16;
    let left = Math.min(Math.max(12, r.left), innerWidth - cw - 12);
    if (top + ch > innerHeight - 12) {
      const above = r.top - pad - 16 - ch;
      if (above >= 12) top = above;
      else if (innerWidth - r.right - pad >= cw + 28) { // a la derecha del elemento
        left = r.right + pad + 16;
        top = Math.min(Math.max(12, r.top), innerHeight - ch - 12);
      } else top = Math.max(12, innerHeight - ch - 12);
    }
    card.style.top = `${top}px`; card.style.left = `${left}px`;
  }

  function endTour() {
    tour.i = -1;
    const root = $("#tour");
    root.hidden = true; root.innerHTML = "";
    document.removeEventListener("keydown", tour.onKey);
    window.removeEventListener("resize", tour.onMove);
    window.removeEventListener("scroll", tour.onMove);
    root.replaceWith(root.cloneNode(false)); // suelta los listeners del contenedor
    $("#btn-tour").focus({ preventScroll: true });
  }

  /* ------------------------------------------------------------------------
     Arranque
     ------------------------------------------------------------------------ */
  function boot() {
    const mode = $("#data-mode");
    mode.textContent = API.label || "API";
    mode.classList.toggle("is-demo", API === window.WebhookMedicMock);
    window.addEventListener("hashchange", route);
    let rt;
    window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => renderECG(true), 200); });
    setInterval(tickClock, 1000);
    window.addEventListener("scroll", queuePlaceToasts, { passive: true });
    window.addEventListener("resize", queuePlaceToasts);
    $("#btn-help").addEventListener("click", openGlossary);
    $("#btn-tour").addEventListener("click", () => startTour(0));
    $("#cta-sala").addEventListener("click", () => {
      const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
      $("#sala")?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
    });
    tickClock();
    route();
    sync().then(() => {
      // ?recorrido=N abre el recorrido en el paso N (útil al presentar o grabar)
      const n = Number(new URLSearchParams(location.search).get("recorrido"));
      if (n >= 1 && n <= TOUR.length) startTour(n - 1); else offerTour();
    });
    ["pointerdown", "keydown", "wheel", "touchstart", "mousemove"].forEach((t) =>
      window.addEventListener(t, markActivity, { passive: true }));
    $("#btn-refresh").addEventListener("click", resumePolling);
    document.addEventListener("visibilitychange", () => {
      // pestaña oculta: sin consultas. Al volver, una consulta inmediata y se retoma el ritmo.
      if (document.visibilityState === "visible" && !poll.stopped) sync();
      schedulePolling();
    });
    schedulePolling();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
