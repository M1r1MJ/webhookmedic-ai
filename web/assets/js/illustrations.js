/* ==========================================================================
   Ilustraciones originales de WebhookMedic (SVG plano y cálido).
   Todo se dibuja aquí desde cero con formas simples; no hay recursos externos.
   ========================================================================== */
(function () {
  "use strict";

  const INK = "#12201E";
  const COAT = "#FFFDF7";
  const COAT_SHADE = "#DCD6C8";
  const PINK = "#FF2E93";

  /* Persona de pie, de frente. Coordenadas locales: pies en (0,0), cabeza arriba (y negativa). */
  function person(o) {
    const {
      x, y, s = 1, skin, hair = "#1C1512", hairStyle = "short", top = COAT, topShade = COAT_SHADE,
      inner = "#7CC4B8", pants = "#24413E", shoes = INK, doctor = false, glasses = false,
      eyesClosed = false, armL, armR, extra = "", cls = "",
    } = o;
    const arm = (pts, cls2 = "") => {
      const [a, b, c] = pts;
      return `<g class="${cls2}"><path d="M${a[0]},${a[1]} Q${b[0]},${b[1]} ${c[0]},${c[1]}" stroke="${top}" stroke-width="11" stroke-linecap="round" fill="none"/>
        <path d="M${a[0]},${a[1]} Q${b[0]},${b[1]} ${c[0]},${c[1]}" stroke="${topShade}" stroke-width="2" stroke-linecap="round" fill="none" opacity=".5" transform="translate(1.5,1.5)"/>
        <circle cx="${c[0]}" cy="${c[1]}" r="5.6" fill="${skin}"/></g>`;
    };
    const hairShapes = {
      short: `<path d="M-17.5,-147 Q-19,-167 0,-167 Q19,-167 17.5,-147 Q14,-158 2,-158 Q-9,-160 -17.5,-147Z" fill="${hair}"/>`,
      curly: [[-13, -156], [-6, -162], [2, -164], [10, -161], [15, -154], [-16, -149], [17, -147]]
        .map(([cx, cy]) => `<circle cx="${cx}" cy="${cy}" r="7.5" fill="${hair}"/>`).join(""),
      bun: `<path d="M-17.5,-147 Q-19,-166 0,-166 Q19,-166 17.5,-147 Q10,-157 0,-156 Q-10,-157 -17.5,-147Z" fill="${hair}"/><circle cx="0" cy="-169" r="8.5" fill="${hair}"/>`,
      long: `<path d="M-18,-146 Q-21,-169 0,-169 Q21,-169 18,-146 L20,-121 Q13,-116 12,-127 L12,-151 Q0,-157 -12,-151 L-12,-127 Q-13,-116 -20,-121Z" fill="${hair}"/>`,
      bald: `<path d="M-16,-150 Q-14,-160 -8,-163" stroke="${hair}" stroke-width="3" fill="none" stroke-linecap="round"/><path d="M16,-150 Q14,-160 8,-163" stroke="${hair}" stroke-width="3" fill="none" stroke-linecap="round"/>`,
    };
    const eyes = eyesClosed
      ? `<path d="M-8.5,-146 Q-6,-143.5 -3.5,-146" stroke="${INK}" stroke-width="1.7" fill="none" stroke-linecap="round"/><path d="M3.5,-146 Q6,-143.5 8.5,-146" stroke="${INK}" stroke-width="1.7" fill="none" stroke-linecap="round"/>`
      : `<circle cx="-6" cy="-146" r="1.9" fill="${INK}"/><circle cx="6" cy="-146" r="1.9" fill="${INK}"/>`;
    const specs = glasses
      ? `<g stroke="${INK}" stroke-width="1.4" fill="none"><circle cx="-6.5" cy="-146" r="5"/><circle cx="6.5" cy="-146" r="5"/><path d="M-1.5,-146 L1.5,-146"/></g>` : "";
    const steth = doctor
      ? `<path d="M-10,-121 Q-13,-99 0,-95 Q13,-99 10,-121" stroke="#2B3B39" stroke-width="2.4" fill="none" stroke-linecap="round"/>` : "";
    const badge = doctor
      ? `<rect x="10" y="-104" width="11" height="8" rx="1.5" fill="#E9F3F1"/><path d="M15.5,-102.5 v5 M13,-100 h5" stroke="#0E6B64" stroke-width="1.6"/>` : "";
    return `<g class="person ${cls}" transform="translate(${x},${y}) scale(${s})">
      <ellipse cx="0" cy="2" rx="32" ry="5" fill="#000" opacity=".16"/>
      <rect x="-13" y="-52" width="10.5" height="52" rx="4" fill="${pants}"/>
      <rect x="2.5" y="-52" width="10.5" height="52" rx="4" fill="${pants}"/>
      <ellipse cx="-8" cy="-1" rx="8.5" ry="4" fill="${shoes}"/><ellipse cx="8" cy="-1" rx="8.5" ry="4" fill="${shoes}"/>
      <rect x="-5" y="-131" width="10" height="14" rx="3" fill="${skin}"/>
      <path d="M-24,-108 Q-26,-119 -13,-121 L13,-121 Q26,-119 24,-108 L30,-45 Q30,-40 25,-40 L-25,-40 Q-30,-40 -30,-45Z" fill="${top}"/>
      <path d="M2,-121 L13,-121 Q26,-119 24,-108 L30,-45 Q30,-40 25,-40 L4,-40Z" fill="${topShade}" opacity=".45"/>
      <path d="M-9,-121 L0,-103 L9,-121Z" fill="${inner}"/>
      ${doctor ? `<path d="M-9,-121 L-2,-90 M9,-121 L2,-90" stroke="${topShade}" stroke-width="2"/>` : ""}
      ${badge}
      ${armL ? arm(armL, "arm-l") : ""}
      <circle cx="-17" cy="-145" r="4" fill="${skin}"/><circle cx="17" cy="-145" r="4" fill="${skin}"/>
      <circle cx="0" cy="-146" r="17.5" fill="${skin}"/>
      ${hairShapes[hairStyle] || ""}
      ${eyes}${specs}
      <circle cx="-10" cy="-140" r="3.2" fill="#E9789A" opacity=".32"/><circle cx="10" cy="-140" r="3.2" fill="#E9789A" opacity=".32"/>
      <path d="M-5,-139 Q0,-134.5 5,-139" stroke="${INK}" stroke-width="1.7" fill="none" stroke-linecap="round"/>
      ${steth}
      ${armR ? arm(armR, "arm-r") : ""}
      ${extra}
    </g>`;
  }

  function plus(x, y, r, color, cls = "") {
    return `<path class="${cls}" d="M${x - r},${y} h${2 * r} M${x},${y - r} v${2 * r}" stroke="${color}" stroke-width="${r * 0.7}" stroke-linecap="round"/>`;
  }

  /* Escena principal: la tienda manda un paquete, dos médicas lo auscultan y el ERP espera. */
  function hero() {
    const G = 292; // línea de piso
    const awningStripes = Array.from({ length: 6 }, (_, i) =>
      `<rect x="${30 + i * 19}" y="138" width="19" height="24" fill="${i % 2 ? "#F6EBD7" : "#5FB3A6"}"/>`).join("");
    const scallops = Array.from({ length: 6 }, (_, i) =>
      `<circle cx="${39.5 + i * 19}" cy="162" r="9.5" fill="${i % 2 ? "#F6EBD7" : "#5FB3A6"}"/>`).join("");

    const store = `
      <g aria-hidden="true">
        <rect x="34" y="160" width="6" height="${G - 160}" fill="#0A3E3B"/><rect x="138" y="160" width="6" height="${G - 160}" fill="#0A3E3B"/>
        ${awningStripes}${scallops}
        <rect x="26" y="132" width="122" height="8" rx="3" fill="#0A3E3B"/>
      </g>`;
    // el mostrador va delante de la tendera para que el letrero no quede tapado
    const counter = `
      <g aria-hidden="true">
        <rect x="40" y="236" width="98" height="${G - 236}" rx="3" fill="#E9D3AE"/>
        <rect x="40" y="236" width="98" height="9" rx="3" fill="#D8BC8E"/>
        <text x="89" y="272" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700" fill="#0A3E3B" letter-spacing="2">TIENDA</text>
      </g>`;

    const storeKeeper = person({
      x: 92, y: G - 2, s: .86, skin: "#B5764B", hair: "#2A1A11", hairStyle: "long",
      top: "#F2B544", topShade: "#C98F22", inner: "#F6EBD7", pants: "#3C3027",
      armL: [[-22, -112], [-34, -88], [-30, -66]],
      armR: [[22, -112], [40, -136], [44, -162]], cls: "is-waving",
      extra: `<path d="M-20,-96 L20,-96 L22,-44 L-22,-44Z" fill="#F6EBD7" opacity=".95"/><path d="M-20,-96 L-12,-112 M20,-96 L12,-112" stroke="#F6EBD7" stroke-width="3"/>`,
    });

    const box = `
      <g class="parcel" aria-hidden="true">
        <circle class="listen-ring" cx="321" cy="252" r="46" fill="none" stroke="${PINK}" stroke-width="2"/>
        <circle class="listen-ring listen-ring--2" cx="321" cy="252" r="46" fill="none" stroke="${PINK}" stroke-width="2"/>
        <rect x="282" y="${G - 70}" width="78" height="70" rx="4" fill="#E4B57E"/>
        <rect x="325" y="${G - 70}" width="35" height="70" rx="3" fill="#CF9C62"/>
        <path d="M282,${G - 70} L294,${G - 84} L372,${G - 84} L360,${G - 70}Z" fill="#EFC896"/>
        <rect x="314" y="${G - 70}" width="13" height="70" fill="#C68F55" opacity=".55"/>
        <rect x="291" y="${G - 46}" width="25" height="18" rx="2" fill="#FFFDF7"/>
        <path d="M295,${G - 40} h17 M295,${G - 34} h11" stroke="#9DA9A6" stroke-width="2" stroke-linecap="round"/>
        <g transform="translate(300 ${G - 96}) rotate(-8)">
          <rect x="0" y="0" width="40" height="26" rx="2" fill="#FFFDF7"/><path d="M0,0 L20,15 L40,0" stroke="#C9C1B2" stroke-width="1.6" fill="none"/>
        </g>
        <path d="M357,${G - 84} L357,${G - 146}" stroke="#FFFDF7" stroke-width="3" stroke-linecap="round"/>
        <g class="flag"><path d="M358,${G - 146} L392,${G - 135} L358,${G - 122}Z" fill="${PINK}"/>
          <text x="369" y="${G - 130}" font-family="Fraunces, serif" font-weight="700" font-size="14" fill="#fff">!</text></g>
      </g>`;

    const docA = person({
      x: 226, y: G, s: 1, skin: "#6B3F25", hair: "#120E0D", hairStyle: "curly", doctor: true, eyesClosed: true,
      inner: "#7CC4B8", pants: "#2E6E67",
      armL: [[-22, -112], [-32, -86], [-24, -64]],
      armR: [[22, -112], [42, -96], [54, -74]],
      extra: `<path d="M0,-95 Q24,-70 54,-74" stroke="#2B3B39" stroke-width="2.4" fill="none"/><circle cx="57" cy="-74" r="5.5" fill="#B9CFCB" stroke="#2B3B39" stroke-width="2"/>`,
    });

    const docB = person({
      x: 424, y: G, s: 1, skin: "#EDB98E", hair: "#5A321E", hairStyle: "bun", doctor: true, glasses: true,
      inner: "#7CC4B8", pants: "#2E6E67",
      armL: [[-22, -112], [-34, -92], [-14, -84]],
      armR: [[22, -112], [32, -92], [12, -86]],
      extra: `<g transform="translate(-16 -110)"><rect x="0" y="0" width="32" height="40" rx="3" fill="#E9D3AE"/><rect x="3" y="4" width="26" height="33" rx="1.5" fill="#FFFDF7"/>
        <rect x="10" y="-3" width="12" height="6" rx="2" fill="#5B6B68"/><path d="M7,13 h18 M7,19 h14 M7,25 h17" stroke="#9DA9A6" stroke-width="1.8" stroke-linecap="round"/>
        <path d="M7,31 l3,3 l6,-7" stroke="${PINK}" stroke-width="2" fill="none" stroke-linecap="round" class="tick"/></g>`,
    });

    const rack = `
      <g aria-hidden="true">
        <text x="598" y="${G - 158}" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="11" font-weight="700" fill="#E8F3F1" letter-spacing="2">ERP</text>
        <rect x="570" y="${G - 150}" width="56" height="150" rx="5" fill="#073431"/>
        ${[0, 1, 2, 3, 4].map((i) => `<rect x="577" y="${G - 141 + i * 28}" width="42" height="20" rx="2" fill="#0E4E49"/>
          <circle class="led ${i === 2 ? "led--alert" : ""}" cx="586" cy="${G - 131 + i * 28}" r="2.6" fill="${i === 2 ? PINK : "#8FD6A8"}"/>
          <path d="M594,${G - 131 + i * 28} h19" stroke="#2F7069" stroke-width="2" stroke-linecap="round"/>`).join("")}
      </g>`;

    const erpPerson = person({
      x: 530, y: G, s: .86, skin: "#F4D2B4", hair: "#7B7B78", hairStyle: "short", glasses: true,
      top: "#2F8077", topShade: "#1C5B54", inner: "#F6EBD7", pants: "#1F2D2B",
      armL: [[-22, -112], [-30, -88], [-8, -80]],
      armR: [[22, -112], [30, -88], [8, -80]],
      extra: `<g transform="translate(-20 -92)"><rect x="0" y="0" width="40" height="26" rx="2.5" fill="#D9E6E3"/><rect x="3" y="3" width="34" height="18" rx="1" fill="#0E4E49"/>
        <path d="M8,15 l5,-5 l4,3 l6,-7 l7,4" stroke="#8FD6A8" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round"/></g>`,
    });

    const decor = [
      plus(250, 64, 7, "rgba(255,255,255,.28)", "float"),
      plus(470, 92, 5, "rgba(255,255,255,.22)", "float float--2"),
      plus(170, 108, 4, "rgba(255,255,255,.2)", "float float--3"),
      plus(395, 40, 6, "rgba(255,46,147,.55)", "float float--2"),
    ].join("");

    return `<svg class="illo illo--hero" viewBox="0 0 640 310" role="img" aria-labelledby="illo-hero-t">
      <title id="illo-hero-t">Ilustración: la tienda manda un paquete con una banderita de alerta; dos médicas lo auscultan con el estetoscopio mientras la persona del ERP espera junto a su servidor.</title>
      <circle cx="322" cy="214" r="132" fill="rgba(255,255,255,.06)"/>
      ${decor}
      <path d="M14,${G + 1} H626" stroke="rgba(255,255,255,.28)" stroke-width="2" stroke-linecap="round"/>
      ${store}${storeKeeper}${counter}${box}${docA}${docB}${rack}${erpPerson}
    </svg>`;
  }

  /* Estado vacío: una doctora con su café y una planta; todo en calma. */
  function calm(message = "Todo en calma") {
    const doc = person({
      x: 118, y: 188, s: .9, skin: "#9C6340", hair: "#1E1410", hairStyle: "bun", doctor: true,
      inner: "#7CC4B8", pants: "#2E6E67",
      armL: [[-22, -112], [-34, -88], [-30, -66]],
      armR: [[22, -112], [30, -90], [10, -96]],
      extra: `<g transform="translate(4 -108)"><rect x="0" y="0" width="14" height="16" rx="3" fill="#FFFDF7" stroke="#0E4744" stroke-width="1.5"/>
        <path d="M14,4 q6,0 6,5 q0,5 -6,5" stroke="#0E4744" stroke-width="1.5" fill="none"/>
        <path class="steam" d="M4,-4 q-3,-5 0,-9 M10,-4 q-3,-5 0,-9" stroke="#8AA7A2" stroke-width="1.4" fill="none" stroke-linecap="round"/></g>`,
    });
    return `<svg class="illo illo--calm" viewBox="0 0 260 200" role="img" aria-label="Ilustración: una doctora toma café junto a una planta; la sala está tranquila.">
      <circle cx="130" cy="118" r="78" fill="#E3EFEC"/>
      <path d="M20,189 H240" stroke="#0E4744" stroke-opacity=".25" stroke-width="2" stroke-linecap="round"/>
      <g transform="translate(196 189)"><path d="M-14,0 L-11,-26 H11 L14,0Z" fill="#D88E5E"/>
        <path d="M0,-26 C-2,-46 -20,-52 -22,-62 C-8,-60 -2,-48 0,-38 C2,-52 12,-62 24,-62 C20,-50 6,-44 0,-26Z" fill="#5E9C73"/></g>
      ${doc}
      <g transform="translate(150 40)"><rect x="0" y="0" width="${Math.max(96, message.length * 7.4)}" height="28" rx="14" fill="#FFFDF7" stroke="#0E4744" stroke-width="1.4"/>
        <path d="M14,28 l-6,9 l14,-9" fill="#FFFDF7" stroke="#0E4744" stroke-width="1.4" stroke-linejoin="round"/><rect x="10" y="25" width="14" height="4" fill="#FFFDF7"/>
        <text x="14" y="18.5" font-family="Instrument Sans, sans-serif" font-size="12.5" font-weight="600" fill="#0E4744">${message}</text></g>
    </svg>`;
  }

  /* Iconos de los pasos de "¿Cómo funciona?" (48×48, trazo). */
  const ICONS = {
    arrive: `<path d="M8 20 L24 12 L40 20 L40 36 L24 44 L8 36Z"/><path d="M8 20 L24 28 L40 20 M24 28 V44"/><path d="M2 8 h12 M10 4 l4 4 l-4 4" class="accent"/>`,
    reject: `<rect x="10" y="6" width="26" height="36" rx="3"/><path d="M15 14 h16 M15 22 h16 M15 30 h10"/><circle cx="36" cy="36" r="9" class="alert-fill"/><path d="M32.5 32.5 l7 7 M39.5 32.5 l-7 7" class="on-alert"/>`,
    diagnose: `<path d="M12 6 v12 a8 8 0 0 0 16 0 V6"/><path d="M20 26 v6 a8 8 0 0 0 16 0 v-4"/><circle cx="36" cy="25" r="4"/><path d="M38 6 l1.6 4 l4 1.6 l-4 1.6 l-1.6 4 l-1.6 -4 l-4 -1.6 l4 -1.6Z" class="accent-fill"/>`,
    heal: `<path d="M10 22 L24 15 L38 22 L38 36 L24 43 L10 36Z"/><path d="M17 28 l5 5 l9 -10" class="accent"/><path d="M6 10 a14 14 0 0 1 24 -4 M30 6 l1 -5 M30 6 l-5 -1"/>`,
  };
  function icon(name) {
    return `<svg class="step-icon" viewBox="0 0 48 48" aria-hidden="true" fill="none" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  }

  window.WebhookMedicArt = { hero, calm, icon };
})();
