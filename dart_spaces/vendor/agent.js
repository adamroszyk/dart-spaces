// Space Cloud agent cursors: friendly 3D arrows + speech bubbles, one per bot (guide, chef, decorator, ...).
// Loaded by the viewer (it imports this module first, for the API adapter). Needs no other viewer changes:
// it shares the viewer's "three" module (import map) and joins whatever scene the viewer renders.
// Optional viewer hooks (see AGENT.md): window.spaceViewer = { scene, camera, highlightObject(obj, ev) -> bool, clearHighlight(),
// focusOn(xyz, {box, bot}) } and a "spacecloud:agent" window event on every action.
//
// Also exports the API adapter (SpaceAPI) used by the viewer, the feed page and the pad, so one file knows both backends:
//   local  = the Mac server (server.py + agent_api.py): /api/spaces/<id>/..., SSE stream
//   v1     = the Cloudflare Worker (SpaceCloud/cloud/CONTRACT.md): /v1/spaces/<id>/..., short polling
// Base: window.SPACE_API_BASE or ?api=<origin> (default: same origin). Kind: window.SPACE_API_KIND / ?kind=local|v1,
// a base ending in /v1, the page being served by server.py (local), else one probe request.
import * as THREE from "three";

const Q = new URLSearchParams(location.search);

// ================================================================ API adapter
export function makeSpaceAPI() {
  // ?api= wins for dev, but on a configured (public) site only towards localhost, so nobody can dress up our domain with another backend
  const qApi = Q.get("api"), qOK = !!qApi && (!window.SPACE_API_BASE || /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/.test(qApi));
  const raw = ((qOK ? qApi : null) ?? window.SPACE_API_BASE ?? "").replace(/\/+$/, "");
  const root = raw.replace(/\/v1$/, "");
  let kind = Q.get("kind") || (qOK ? null : window.SPACE_API_KIND) || (raw.endsWith("/v1") ? "v1" : null);
  if (!kind && window.SPACE_SERVED_BY === "local" && !raw) kind = "local";
  const memo = `spaceapi:${root || location.origin}`;
  if (!kind) kind = sessionStorage.getItem(memo);
  let ready = null;
  const json = async (url, opt) => {
    const r = await fetch(url, opt);
    let j = null; try { j = await r.json(); } catch { /* not json */ }
    if (!r.ok) { const e = new Error(j?.error || `HTTP ${r.status}`); e.status = r.status; e.body = j; throw e; }
    return j;
  };
  const post = (url, body, headers = {}) => json(url, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });
  const api = {
    root, get kind() { return kind; },
    // resolves "local" | "v1"
    detect(sid) {
      if (kind) return Promise.resolve(kind);
      return ready ??= (async () => {
        try {
          const r = await fetch(sid ? `${root}/v1/spaces/${sid}` : `${root}/v1/feed`);
          kind = r.ok && (r.headers.get("content-type") || "").includes("json") ? "v1" : "local";
        } catch { kind = "local"; }
        try { sessionStorage.setItem(memo, kind); } catch { }
        return kind;
      })();
    },
    space: sid => kind === "v1" ? `${root}/v1/spaces/${sid}` : `${root}/api/spaces/${sid}`,
    file: (sid, p) => `${api.space(sid)}/file/${p}`,
    agentUrl: (sid, sub = "") => `${api.space(sid)}/agent${sub}`,
    thumb: sid => api.file(sid, kind === "v1" ? "thumb" : "thumb.jpg"),   // v1: extension-free alias -> thumb.avif (iPhone) | thumb.webp (GPU)
    og: sid => api.file(sid, kind === "v1" ? "og.jpg" : "thumb.jpg"),
    detectionsUrl: sid => kind === "v1" ? api.file(sid, "detections.json") : `${api.space(sid)}/detections.json`,
    // point cloud candidates, best first: {url, format: "q9" | "bin"}
    pointSources: sid => kind === "v1" ? [{ url: api.file(sid, "points.q9"), format: "q9" }, { url: api.file(sid, "points.bin"), format: "bin" }]
                                        : [{ url: `${api.space(sid)}/points.bin`, format: "bin" }],
    meshSources: sid => kind === "v1" ? [{ url: api.file(sid, "mesh.mo"), format: "mo" }, { url: api.file(sid, "mesh.bin"), format: "bin" }]
                                      : [{ url: api.file(sid, "mesh.bin"), format: "bin" }],
    transport: () => kind === "v1" || !window.EventSource ? "poll" : "sse",
    status: sid => json(api.space(sid)),
    scene: sid => json(api.agentUrl(sid, "/scene")),
    ask: (sid, q, bot) => post(`${api.space(sid)}/ask`, { q, bot }),
    act: (sid, action, token) => post(api.agentUrl(sid), action, token ? { "X-Agent-Token": token } : {}),
    comments: async sid => { try { return (await json(`${api.space(sid)}/comments`)).items || []; } catch (e) { if (e.status === 404) return []; throw e; } },
    postComment: (sid, c) => post(`${api.space(sid)}/comments`, c),
    report: (body) => post(kind === "v1" ? `${root}/v1/report` : `${root}/api/report`, body),
    async feed(cursor) {
      if (kind === "v1") return json(`${root}/v1/feed${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ""}`);
      // local: every finished scan on this Mac (dev only; the cloud feed lists featured spaces only)
      const list = await json(`${root}/api/spaces`);
      return { items: list.filter(s => s.state === "done").map(s => ({ id: s.id, name: s.name, objects: s.objects, created: s.created, thumb: `${root}/api/spaces/${s.id}/file/thumb.jpg` })), next: null };
    },
    // share link: same page host, keeps ?api / ?kind so a dev link still points at the same backend
    viewUrl(sid) {
      const u = new URL(`/s/${sid}`, location.origin);
      for (const k of ["api", "kind"]) if (Q.get(k)) u.searchParams.set(k, Q.get(k));
      return u.toString();
    },
  };
  return api;
}
export const SpaceAPI = window.SpaceAPI ??= makeSpaceAPI();

// ================================================================ bots
export const BOTS = {
  guide: { id: "guide", name: "Guide", emoji: "🧭", color: "#c7ff3d", hint: "tours, finds things" },
  chef: { id: "chef", name: "Chef", emoji: "🍳", color: "#ff459e", hint: "food, kitchen, dinner" },
  decorator: { id: "decorator", name: "Decorator", emoji: "🎨", color: "#8c5cff", hint: "style, layout, upgrades" },
};
const EXTRA = ["#3dffd0", "#ffb23d", "#5cb8ff"];
function botOf(ev) {
  const b = ev.bot;
  if (!b) return BOTS.guide;
  if (typeof b === "string") {
    if (BOTS[b]) return BOTS[b];
    const h = [...b].reduce((a, c) => a * 31 + c.charCodeAt(0) | 0, 7);
    return (BOTS[b] = { id: b, name: b.replace(/^./, c => c.toUpperCase()), emoji: "🤖", color: EXTRA[Math.abs(h) % EXTRA.length] });
  }
  const id = String(b.id || b.name || "bot");
  return (BOTS[id] = { ...(BOTS[id] || { emoji: "🤖", color: EXTRA[Object.keys(BOTS).length % EXTRA.length] }), ...b, id });
}

const SID = window.SPACE_SID || Q.get("id") || (location.pathname.match(/\/[sa]\/([a-z0-9]{10})/) || [])[1];
const UP = new THREE.Vector3(0, 1, 0);

// ================================================================ shared geometry
function arrowGeometry() {
  // symmetrical arrowhead with a notch (tip at origin, body towards +y), extruded with soft bevels
  const s = new THREE.Shape();
  s.moveTo(0, 0); s.lineTo(0.5, 0.98); s.quadraticCurveTo(0.52, 1.06, 0.44, 1.04);
  s.lineTo(0, 0.76); s.lineTo(-0.44, 1.04); s.quadraticCurveTo(-0.52, 1.06, -0.5, 0.98); s.lineTo(0, 0);
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.16, bevelEnabled: true, bevelThickness: 0.07, bevelSize: 0.06, bevelSegments: 4, curveSegments: 8 });
  g.translate(0, 0, -0.08); g.computeVertexNormals();
  return g;
}
const GEO = arrowGeometry(), RING = new THREE.RingGeometry(0.86, 1, 64), DISC = new THREE.CircleGeometry(1, 32);
// "Foil Dart" (cursor-ideas/character.md §A): pearl base + thin-film iridescence that shifts hue with the view angle
// (lime -> pink -> violet -> cyan), clearcoat glints, and a dark inverted-hull rim so it reads on bright and dark rooms.
const FOIL_VS = `varying vec3 vN; varying vec3 vV; varying vec3 vP;
void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); vP = position;
  gl_Position = projectionMatrix * mv; }`;
const FOIL_FS = `uniform float uTime, uSpeed, uIri, uOpacity; uniform vec3 uTint, uMood;
varying vec3 vN; varying vec3 vV; varying vec3 vP;
vec3 foil(float t){ t = fract(t) * 4.0;
  vec3 a = vec3(0.80, 1.00, 0.30), b = vec3(1.00, 0.36, 0.68), c = vec3(0.62, 0.45, 1.00), d = vec3(0.42, 0.92, 1.00);
  return t < 1.0 ? mix(a, b, smoothstep(0.0, 1.0, t)) : t < 2.0 ? mix(b, c, smoothstep(1.0, 2.0, t)) : t < 3.0 ? mix(c, d, smoothstep(2.0, 3.0, t)) : mix(d, a, smoothstep(3.0, 4.0, t)); }
void main(){
  vec3 n = normalize(vN); if (!gl_FrontFacing) n = -n; vec3 v = normalize(vV);
  float ndv = clamp(dot(n, v), 0.0, 1.0), fr = pow(1.0 - ndv, 2.0);
  // film "thickness": view angle + a soft sweep across the body + slow drift; the hue band moves as the dart turns
  float film = (1.0 - ndv) * 0.85 + vP.y * 0.75 - vP.x * 0.45 + vP.z * 0.6 + 0.22 + uTime * uSpeed;
  vec3 L = normalize(vec3(-0.45, 0.85, 0.55));
  float dif = 0.62 + 0.38 * max(dot(n, L), 0.0);
  vec3 pearl = mix(vec3(0.97, 0.97, 1.0), uTint, 0.14) * uMood * dif;
  vec3 col = mix(pearl, foil(film) * (0.78 + 0.3 * dif), clamp(uIri * (0.72 + 0.28 * fr), 0.0, 1.0));
  vec3 h = normalize(L + v);
  col += vec3(pow(max(dot(n, h), 0.0), 70.0) * 0.95 + pow(max(dot(n, normalize(vec3(0.7, -0.2, 0.7) + v)), 0.0), 18.0) * 0.18);   // clearcoat
  col *= 0.84 + 0.16 * ndv;
  gl_FragColor = vec4(col, uOpacity);
}`;
// rim: the same arrow scaled about its centre, back faces only, drawn first (classic inverted hull)
const HULL = (() => { const g = GEO.clone(); g.computeBoundingBox(); const c = g.boundingBox.getCenter(new THREE.Vector3()); g.translate(-c.x, -c.y, -c.z); g.userData.c = c; return g; })();
const CONTACT = new THREE.RingGeometry(0.8, 1, 48), CONTACT_DARK = new THREE.RingGeometry(0.66, 1.12, 48);
const TRI = new THREE.CircleGeometry(1, 3), DOT = new THREE.CircleGeometry(0.6, 8);
const PUFF_TRI = 10, PUFF_DOT = 6, PUFF_LIFE = 0.5;
const FOIL_COLS = ["#c7ff3d", "#ff5fa2", "#9b6bff", "#6ee7ff", "#ffffff"].map(c => new THREE.Color(c));
const LIME = new THREE.Color("#c7ff3d");
const BOXE = new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)), BOXG = new THREE.BoxGeometry(1, 1, 1);
const world = new THREE.Group(); world.name = "agentCursors"; world.renderOrder = 999;

// ================================================================ CSS
const css = document.createElement("style");
css.textContent = `
.agentBubble{position:fixed;left:0;top:0;z-index:50;max-width:min(290px,64vw);padding:10px 16px 11px;border-radius:22px;background:linear-gradient(#fffaf2,#f4ece0);color:#6b5642;
 font:600 15px/1.35 ui-rounded,"SF Pro Rounded",system-ui,-apple-system,sans-serif;box-shadow:inset 0 1px 0 #fff,0 1px 0 #d9ccb8,0 12px 30px rgba(0,0,0,.35);pointer-events:none;opacity:0;
 transform-origin:var(--ox,100%) 50%;transition:opacity .25s ease, scale .35s cubic-bezier(.2,1.6,.4,1);scale:.85;white-space:pre-wrap;will-change:left,top}
.agentBubble.on{opacity:1;scale:1}
.agentBubble::after{content:"";position:absolute;top:calc(50% - 7px);width:14px;height:14px;background:#f8f1e6;border-radius:3px;rotate:45deg;right:-5px}
.agentBubble.right::after{right:auto;left:-5px}
.agentBubble.me .who{display:none}
.agentBubble.notail::after{display:none}
.agentBubble .who{display:block;font:900 11px ui-rounded,system-ui;letter-spacing:.04em;text-transform:uppercase;color:#0008;margin-bottom:2px}
.agentBubble .who i{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--bc);margin-right:5px;vertical-align:0;box-shadow:0 0 0 1.5px #0002}
.agentBubble .caret{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--bc);margin-left:5px;vertical-align:1px;animation:agentBlink 1s infinite;box-shadow:0 0 0 1px #0003}
.agentTag{position:fixed;left:0;top:0;z-index:49;padding:4px 10px 4px 7px;border-radius:999px;background:var(--bc);color:#0a0a0a;font:900 12px ui-rounded,system-ui;
 pointer-events:none;opacity:0;transition:opacity .3s;white-space:nowrap;box-shadow:0 6px 18px #0007}
.agentTag.on{opacity:1}
@keyframes agentBlink{50%{opacity:.2}}
body.agent-on .tag{opacity:.35;transition:opacity .4s} body.agent-on #tag{display:none!important}`;
document.head.appendChild(css);

// ================================================================ one cursor per bot
const now = () => performance.now() / 1000;
const ease = (u) => u < 0.5 ? 4 * u * u * u : 1 - Math.pow(-2 * u + 2, 3) / 2;
const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
// flight progress: ease-in-out plus one ~6 % overshoot past the target that settles back by u = 1 (zero speed at both ends);
// k scales the overshoot down on long flights so it stays a nudge, not a lunge
const flight = (u, k = 1) => { const x = Math.min(1, Math.max(0, (u - 0.6) / 0.4)); return ease(u) + 0.088 * k * Math.sin(Math.PI * x) ** 2; };
const MOODS = { happy: 0xffffff, wow: 0xfff3c4, curious: 0xe3ecff, thinking: 0xeee4ff, alert: 0xffd9d9 };
let cam = null, renderer = null, sceneInfo = null, highlightOwner = null;
const cursors = new Map();
// "thinking" orbs (owner ref 2026-12-16: glossy lime/pink/cyan beads circling inside a liquid-glass dart)
const ORB_GEO = new THREE.SphereGeometry(1, 20, 14);
const ORB_VS = `varying vec3 vN; varying vec3 vV; void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }`;
const ORB_FS = `uniform vec3 uC; uniform float uO; varying vec3 vN; varying vec3 vV;
void main(){ vec3 n = normalize(vN), v = normalize(vV), L = normalize(vec3(-0.4, 0.85, 0.6));
  float ndl = max(dot(n, L), 0.0), ndv = clamp(dot(n, v), 0.0, 1.0);
  vec3 col = uC * (0.55 + 0.5 * ndl) + vec3(pow(max(dot(n, normalize(L + v)), 0.0), 48.0)) * 0.9 + uC * pow(1.0 - ndv, 2.0) * 0.6;
  gl_FragColor = vec4(col, uO); }`;
const ORB_COLS = ["#c7ff3d", "#ff5fa2", "#6ee7ff"];

class Cursor {
  constructor(bot) {
    this.bot = bot; const col = new THREE.Color(bot.color);
    this.root = new THREE.Group(); this.root.visible = false;
    this.arrow = new THREE.Group(); this.root.add(this.arrow);
    this.bodyMat = new THREE.ShaderMaterial({ vertexShader: FOIL_VS, fragmentShader: FOIL_FS, transparent: true, uniforms: {
      uTime: { value: 0 }, uSpeed: { value: 0.07 }, uIri: { value: 0.9 }, uOpacity: { value: 1 },
      uTint: { value: col.clone() }, uMood: { value: new THREE.Color(1, 1, 1) } } });
    const body = new THREE.Mesh(GEO, this.bodyMat); body.renderOrder = 1001;
    // dark rim with a hint of the bot's colour (the accent), so the white/foil body never melts into a bright wall
    const rim = new THREE.Mesh(HULL, new THREE.MeshBasicMaterial({ color: new THREE.Color("#0d0b16").lerp(col, 0.035), side: THREE.BackSide, transparent: true }));
    rim.position.copy(HULL.userData.c); rim.scale.set(1.16, 1.11, 1.5); rim.renderOrder = 1000;
    this.ghost = new THREE.Mesh(GEO, new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.3, depthTest: false, depthWrite: false }));
    this.ghost.renderOrder = 998;                    // seen through the cloud when something covers the cursor
    this.arrow.add(this.ghost, rim, body);
    const flat = (g) => { const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0, depthWrite: false, depthTest: false, side: THREE.DoubleSide })); m.rotation.x = -Math.PI / 2; m.renderOrder = 997; return m; };
    this.ring = flat(RING); this.ring2 = flat(RING); this.dot = flat(DISC);
    // lime contact ring (the "laser ring" landing marker, character.md §E): snaps onto the surface on touchdown
    this.contactDark = flat(CONTACT_DARK); this.contactDark.material.color.set("#07060c");
    this.contact = flat(CONTACT); this.contact.material.color.copy(LIME);
    this.rings = new THREE.Group(); this.rings.add(this.ring, this.ring2, this.dot, this.contactDark, this.contact); this.root.add(this.rings);
    // landing puff: 10 foil triangles + 6 dots, 0.5 s
    const puffMat = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide, depthWrite: false, transparent: true });
    this.puffTri = new THREE.InstancedMesh(TRI, puffMat, PUFF_TRI); this.puffDot = new THREE.InstancedMesh(DOT, puffMat, PUFF_DOT);
    this.puff = [];
    for (const [m, k] of [[this.puffTri, PUFF_TRI], [this.puffDot, PUFF_DOT]]) {
      m.frustumCulled = false; m.renderOrder = 1002; m.count = 0;
      for (let i = 0; i < k; i++) {
        const c0 = i % 4 === 3 ? col : FOIL_COLS[(i * 7 + k) % FOIL_COLS.length];
        m.setColorAt(i, c0);
        this.puff.push({ m, i, p: new THREE.Vector3(), v: new THREE.Vector3(), s: 0, spin: 0, w: 0 });
      }
      m.instanceColor.needsUpdate = true; this.root.add(m);
    }
    this.puffT = -1;
    this.boxMat = new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0, depthTest: false });
    this.orbs = ORB_COLS.map(c => { const m = new THREE.Mesh(ORB_GEO, new THREE.ShaderMaterial({ vertexShader: ORB_VS, fragmentShader: ORB_FS, transparent: true,
      uniforms: { uC: { value: new THREE.Color(c) }, uO: { value: 0 } } })); m.renderOrder = 1002; m.visible = false; this.root.add(m); return m; });
    this.think = 0; this.lastN = 0;
    this.box = new THREE.LineSegments(BOXE, this.boxMat); this.box.renderOrder = 996;
    this.boxFill = new THREE.Mesh(BOXG, new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0, depthWrite: false }));
    this.root.add(this.box, this.boxFill);
    world.add(this.root);
    this.col = col;
    this.bubble = document.createElement("div"); this.bubble.className = "agentBubble" + (bot.id === "dart" ? " me" : ""); this.bubble.style.setProperty("--bc", bot.color);
    this.tag = document.createElement("div"); this.tag.className = "agentTag"; this.tag.style.setProperty("--bc", bot.color);
    this.tag.textContent = `${bot.emoji || "🤖"} ${bot.name}`;
    document.body.append(this.tag, this.bubble);
    Object.assign(this, {
      tip: new THREE.Vector3(), from: new THREE.Vector3(), ctrl: new THREE.Vector3(), to: new THREE.Vector3(),
      t0: 0, dur: 0, landed: 0, shown: 0, hiding: 0, has: false, boxC: null, boxS: null, boxT: 0, boxHidden: false, mood: "happy",
      text: "", typed: 0, typeT: 0, sayUntil: 0, bubbleOn: false, pendingSay: null, want: null, tagAt: null, lastAct: 0,
      back: new THREE.Vector3(), antic: 0, dist: 0, lastLen: 0.14, idle: false, phase: Math.random() * 6.28, puffed: false,
    });
  }
  get visible() { return this.root.visible && !this.hiding; }

  point(xyz, ev = {}) {
    const t = new THREE.Vector3(...xyz), n = now();
    const wasHere = this.has && this.root.visible && !this.hiding;
    if (!wasHere) {                                                // arrive from above, near the viewer side
      const start = t.clone().addScaledVector(UP, 0.9);
      if (cam) start.lerp(cam.position, 0.25);
      this.tip.copy(start); this.shown = n; this.has = true;
    }
    this.hiding = 0; this.root.visible = true; this.lastAct = n;
    this.from.copy(this.tip); this.to.copy(t);
    const d = this.from.distanceTo(this.to);
    this.ctrl.copy(this.from).add(this.to).multiplyScalar(0.5).addScaledVector(UP, 0.18 + d * 0.35);
    // motion (character.md §2): duration = clamp(0.6 s + 0.35 s/m, 0.7, 2.2); a 120 ms pull-back first when it was already
    // hovering somewhere (anticipation), then the arc, a ~6 % overshoot and a damped settle
    this.t0 = n; this.dur = Math.min(2.2, Math.max(0.7, 0.6 + d * 0.35)); this.landed = 0; this.puffed = false;
    this.dist = d; this.antic = wasHere && d > 0.05 ? 0.12 : 0;
    this.back.copy(this.ctrl).sub(this.from); if (this.back.lengthSq() < 1e-8) this.back.set(0, 1, 0); this.back.normalize();
    this.idle = !!ev._idle;
    if (ev.box) { this.boxC = new THREE.Vector3(...ev.box.center); this.boxS = new THREE.Vector3(...ev.box.size); } else this.boxC = null;
    this.boxT = n + this.dur * 0.7; this.boxHidden = false;
    if (ev.mood) this.mood = ev.mood;
    activeChanged();
  }
  say(text, hold = 0) {
    this.text = text || ""; this.typed = 0; this.typeT = now(); this.bubbleOn = !!this.text; this.hold = Math.min(30, Math.max(0, +hold || 0));
    this.sayUntil = this.text ? Infinity : 0; this.lastAct = now();
    this.bubble.classList.toggle("on", this.bubbleOn); this.renderBubble();
  }
  hide() {
    this.hiding = now(); this.say(""); this.boxC = null; this.pendingSay = null;
    if (highlightOwner === this) { highlightOwner = null; window.spaceViewer?.clearHighlight?.(); }
    activeChanged();
  }
  renderBubble() {
    const chars = [...this.text], shown = chars.slice(0, this.typed).join("");
    this.bubble.innerHTML = `<span class="who"><i></i></span>`;
    this.bubble.firstChild.append(`${this.bot.emoji || ""} ${this.bot.name}`);
    this.bubble.append(document.createTextNode(shown));
    if (this.typed < chars.length) { const c = document.createElement("span"); c.className = "caret"; this.bubble.append(c); }
  }

  update(r, n) {
    this.want = null; this.tagAt = null;
    if (!this.root.visible) return;
    const tt = n - this.t0, A = this.antic;
    const u = this.dur > 0 ? Math.min(1, Math.max(0, (tt - A) / this.dur)) : 1;
    const capK = Math.min(1, (0.55 * this.lastLen) / Math.max(1e-3, 0.06 * this.dist));        // overshoot never more than ~half a dart
    const e = flight(u, capK), eLead = flight(Math.min(1, u + 0.08 / Math.max(0.05, this.dur)), capK);   // the tip "looks" 80 ms ahead
    const a = this.from, c = this.ctrl, b = this.to;
    const bez = (t, out) => out.set(0, 0, 0).addScaledVector(a, (1 - t) ** 2).addScaledVector(c, 2 * (1 - t) * t).addScaledVector(b, t * t);
    const pos = bez(e, new THREE.Vector3());
    const vel = c.clone().sub(a).multiplyScalar(2 * (1 - eLead)).addScaledVector(b.clone().sub(c), 2 * eLead);
    const speed = Math.min(1, Math.abs(flight(Math.min(1, u + 0.02), 1) - flight(Math.max(0, u - 0.02), 1)) / 0.04 / 1.6);   // 0..1
    if (e >= 1 && !this.landed) this.landed = n;                   // first touch (before the overshoot settles)
    // anticipation: a short pull-back against the direction of travel, released as the flight starts
    if (A > 0) {
      const k = tt < A ? Math.sin(Math.PI / 2 * tt / A) : 1 - smooth(A, A + 0.2, tt);
      pos.addScaledVector(this.back, -0.38 * this.lastLen * k);
    }
    const aim = landingAim();
    const flyDir = vel.lengthSq() > 1e-6 ? vel.clone().normalize() : aim;
    const dir = flyDir.lerp(aim, smooth(0.45, 1, u)).normalize();
    const dist = cam ? cam.position.distanceTo(pos) : 3;
    const appear = Math.min(1, (n - this.shown) / 0.45), out = this.hiding ? Math.max(0, 1 - (n - this.hiding) / 0.35) : 1;
    const pop = appear < 1 ? 1 + 0.25 * Math.sin(appear * Math.PI) : 1;
    const tc = this.landed ? n - this.landed : -1;
    const landPop = tc >= 0 && tc < 0.28 ? 1 + 0.15 * Math.sin(Math.PI * tc / 0.28) : 1;                // +15 % impact pop
    const H = r ? r.domElement.clientHeight || innerHeight : innerHeight;
    const pxPerM = cam ? H / (2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2) * Math.max(0.05, dist)) : 300;
    // constant apparent size: ~68 px on screen wherever the camera is (clamped 3 cm .. 1.5 m in the room)
    const base = Math.min(1.5, Math.max(0.03, 68 / pxPerM));
    this.lastLen = base;
    const len = base * smooth(0, 1, appear) * pop * landPop * out;
    if (this.hiding && out <= 0) {
      this.root.visible = false; this.has = false; this.bubble.classList.remove("on"); this.tag.classList.remove("on"); activeChanged(); return;
    }
    // hover offset: a small gap above the surface; idle (talking, nothing pointed at) = slow 0.4 Hz bob, pointing = still
    let off = 0.08 * len;
    const dtk = Math.min(0.1, Math.max(0, n - (this.lastN || n))); this.lastN = n;
    this.think += ((this.mood === "thinking" ? 1 : 0) - this.think) * Math.min(1, dtk * 5);
    if (this.think > 0.01) off += len * this.think * (0.35 + 0.12 * Math.sin(n * 2.6));   // lifts off and floats while it thinks
    if (this.idle && this.landed) off += 0.12 * len * Math.sin((n - this.landed) * 2.513 + this.phase) * smooth(0, 0.6, tc);
    this.tip.copy(pos);
    const tipPos = pos.clone().addScaledVector(dir, -off);
    // orientation: local -y = dir (tail -> tip), face the camera
    const yAxis = dir.clone().negate();
    const view = cam ? cam.position.clone().sub(tipPos).normalize() : new THREE.Vector3(0, 0, 1);
    let zAxis = view.clone().addScaledVector(yAxis, -view.dot(yAxis));
    if (zAxis.lengthSq() < 1e-6) zAxis.set(0, 0, 1); zAxis.normalize();
    let roll = this.landed ? (this.idle ? Math.sin((n - this.landed) * 1.3 + this.phase) * 0.1 : 0) : Math.sin(n * 9) * 0.05 * (1 - u);   // idle ±6° sway
    if (this.mood === "wow" && tc >= 0) roll += Math.PI * 2 * ease(Math.min(1, tc / 0.7));          // celebrate: barrel roll
    zAxis.applyAxisAngle(yAxis, roll);
    const xAxis = new THREE.Vector3().crossVectors(yAxis, zAxis).normalize();
    this.arrow.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(xAxis, yAxis, zAxis));
    this.arrow.position.copy(tipPos);
    // squash & stretch, volume-preserving: up to +12 % along travel at peak speed, -6 % on touchdown
    const sq = this.landed ? 1 - 0.06 * Math.sin(Math.PI * Math.min(1, tc / 0.18)) : 1 + 0.12 * speed * (1 - smooth(0.8, 1, u));
    this.arrow.scale.set(len / Math.sqrt(sq), Math.max(1e-4, len * sq), len / Math.sqrt(sq));
    // foil: mood tints the pearl, "thinking" spins the hue faster
    const U = this.bodyMat.uniforms;
    U.uTime.value = n; U.uSpeed.value = this.mood === "thinking" ? 0.6 : 0.07; U.uMood.value.setHex(MOODS[this.mood] || 0xffffff);
    U.uIri.value = 0.9; U.uOpacity.value = 1;
    this.ghost.material.opacity = 0.22 * out;
    // target marker: lime contact ring + two expanding rings in the bot's colour + soft dot on the surface
    const marked = this.landed && !this.hiding;
    const rs = this.boxS ? Math.min(0.45, Math.max(0.1, Math.min(this.boxS.x, this.boxS.z) * 0.45)) : 0.12;
    this.rings.position.copy(this.to).addScaledVector(UP, 0.004);
    [this.ring, this.ring2].forEach((rg, i) => {
      const ph = ((n - (this.landed || n)) / 1.6 + i * 0.5) % 1;
      rg.scale.setScalar(rs * (0.35 + ph * 0.9));
      rg.material.opacity = marked ? 0.7 * (1 - ph) * smooth(0.15, 0.45, tc) : 0;
    });
    const snap = marked ? smooth(0, 0.22, tc) : 0, cr = Math.max(0.045, 0.5 * len) * (1 + 0.6 * (1 - snap) ** 2);
    this.contact.scale.setScalar(cr); this.contactDark.scale.setScalar(cr);
    this.contact.material.opacity = 0.95 * snap; this.contactDark.material.opacity = 0.4 * snap;
    this.dot.scale.setScalar(rs * 0.18); this.dot.material.opacity = marked ? 0.6 * smooth(0, 0.3, tc) : 0;
    this.updatePuff(n, len);
    { // thinking: three beads orbit the body on a tilted ring, the dart breathes
      const tk = this.think, body = tipPos.clone().addScaledVector(dir, -0.55 * len), R = 0.62 * len;
      this.orbs.forEach((m, k) => {
        m.visible = tk > 0.02; if (!m.visible) return;
        const a = n * 2.4 + k * 2.0944, w = Math.sin(n * 1.7 + k);
        m.position.copy(body).addScaledVector(xAxis, Math.cos(a) * R).addScaledVector(zAxis, Math.sin(a) * R * 0.55).addScaledVector(yAxis, Math.sin(a) * R * 0.35 + w * 0.05 * len);
        m.scale.setScalar(len * 0.1 * tk * (1 + 0.18 * Math.sin(n * 5 + k * 2)));
        m.material.uniforms.uO.value = Math.min(1, tk * 1.2) * out;
      });
      if (tk > 0.02) this.arrow.scale.multiplyScalar(1 + 0.04 * tk * Math.sin(n * 3.2));
    }
    // object box (when the viewer isn't highlighting this bot's segment itself)
    const showBox = this.boxC && !this.boxHidden;
    const bo = showBox && n > this.boxT && !this.hiding ? smooth(0, 0.5, n - this.boxT) : 0;
    this.boxMat.opacity = 0.9 * bo * (0.8 + 0.2 * Math.sin(n * 4));
    this.boxFill.material.opacity = 0.07 * bo;
    if (showBox) {
      const grow = 1.04 + 0.06 * (1 - bo);
      this.box.position.copy(this.boxC); this.box.scale.copy(this.boxS).multiplyScalar(grow);
      this.boxFill.position.copy(this.boxC); this.boxFill.scale.copy(this.boxS).multiplyScalar(grow);
    }
    this.box.visible = this.boxFill.visible = !!showBox;
    this.layout(r, this.arrow.position.clone().addScaledVector(dir, -len * 0.75), len);
  }

  // 16-particle foil puff on touchdown: thin while flying, spreads only at the target
  updatePuff(n, len) {
    if (this.landed && !this.puffed && !this.idle && !this.hiding) {
      this.puffed = true; this.puffT = n;
      for (const q of this.puff) {
        const th = Math.random() * Math.PI * 2, up = 0.35 + Math.random() * 0.65, sp = len * (6 + Math.random() * 5);
        q.p.copy(this.to).addScaledVector(UP, 0.02 * len);
        q.v.set(Math.cos(th) * (1 - up * 0.6), up, Math.sin(th) * (1 - up * 0.6)).normalize().multiplyScalar(sp);
        q.s = len * (q.m === this.puffTri ? 0.17 + Math.random() * 0.1 : 0.09 + Math.random() * 0.05);
        q.spin = Math.random() * 6.28; q.w = (Math.random() - 0.5) * 18;
      }
    }
    const age = this.puffT >= 0 ? n - this.puffT : 1e9, live = age < PUFF_LIFE && cam;
    this.puffTri.count = live ? PUFF_TRI : 0; this.puffDot.count = live ? PUFF_DOT : 0;
    if (!live) return;
    const m4 = new THREE.Matrix4(), q4 = new THREE.Quaternion(), sv = new THREE.Vector3(), pv = new THREE.Vector3(), roll = new THREE.Quaternion(), Z = new THREE.Vector3(0, 0, 1);
    const k = age / PUFF_LIFE, shrink = 1 - k * k;
    for (const q of this.puff) {
      pv.copy(q.p).addScaledVector(q.v, age * (1 - 0.5 * k)).addScaledVector(UP, -3 * len * age * age);   // drag + a little gravity
      q4.copy(cam.quaternion).multiply(roll.setFromAxisAngle(Z, q.spin + q.w * age));
      sv.setScalar(Math.max(1e-4, q.s * shrink));
      q.m.setMatrixAt(q.i, m4.compose(pv, q4, sv));
    }
    this.puffTri.instanceMatrix.needsUpdate = true; this.puffDot.instanceMatrix.needsUpdate = true;
  }

  // desired screen position of bubble / name tag (final placement happens in layoutAll, which keeps bubbles apart)
  layout(r, anchor, len) {
    if (!cam) return;
    const rect = r.domElement.getBoundingClientRect();
    const p = anchor.clone().project(cam);
    const behind = p.z > 1;
    let sx = rect.left + (p.x + 1) / 2 * rect.width, sy = rect.top + (1 - p.y) / 2 * rect.height;
    if (behind) { sx = rect.left + rect.width - sx; sy = rect.top + rect.height - 40; }
    const pxPerM = rect.height / (2 * Math.tan(THREE.MathUtils.degToRad(cam.fov) / 2) * Math.max(0.1, cam.position.distanceTo(anchor)));
    const gap = 18 + len * pxPerM * 0.45;
    if (this.bubble.classList.contains("on")) {
      const w = this.bubble.offsetWidth, h = this.bubble.offsetHeight;
      const right = sx - gap - w < 12;
      this.want = { x: right ? sx + gap : sx - gap - w, y: sy - h / 2, w, h, right, sy };
    } else if (!this.hiding) this.tagAt = { x: sx + gap * 0.5, y: sy - 34 };
  }
}

function landingAim() {
  // like a mouse cursor in the room: tail up and to the left on screen (plus a bit of world-up), tip on the target,
  // so the arrow is never seen end-on and the bubble (left of it) never covers the target
  if (!cam) return new THREE.Vector3(0.35, -1, 0).normalize();
  const e = cam.matrixWorld.elements;
  const right = new THREE.Vector3(e[0], e[1], e[2]).normalize(), up = new THREE.Vector3(e[4], e[5], e[6]).normalize();
  return up.addScaledVector(right, -0.5).addScaledVector(UP, 0.35).normalize().negate();   // direction tail -> tip
}

// place all bubbles: clamp to the screen, then push apart vertically so two bots never cover each other
function layoutAll() {
  const list = [...cursors.values()].filter(c => c.want);
  list.sort((a, b) => a.want.y - b.want.y);
  const placed = [], M = 8, W = innerWidth, H = innerHeight;
  for (const c of list) {
    const w = c.want;
    let x = Math.min(Math.max(12, w.x), W - w.w - 12), y = Math.min(Math.max(12, w.y), H - w.h - 12);
    for (let pass = 0; pass < 4; pass++) {
      const hit = placed.find(o => x < o.x + o.w + M && x + w.w + M > o.x && y < o.y + o.h + M && y + w.h + M > o.y);
      if (!hit) break;
      const down = hit.y + hit.h + M;
      y = down + w.h < H - 12 ? down : Math.max(12, hit.y - w.h - M);
    }
    placed.push({ x, y, w: w.w, h: w.h });
    const el = c.bubble, moved = Math.abs(y - w.y) > 24;
    el.classList.toggle("right", w.right); el.classList.toggle("notail", moved);
    el.style.setProperty("--ox", w.right ? "0%" : "100%");
    el.style.left = Math.round(x) + "px"; el.style.top = Math.round(y) + "px";
  }
  for (const c of cursors.values()) {
    const on = !!c.tagAt && cursors.size > 1;   // name tags only matter when several bots are around
    c.tag.classList.toggle("on", on);
    if (on) { c.tag.style.left = Math.round(Math.min(c.tagAt.x, W - 120)) + "px"; c.tag.style.top = Math.round(Math.max(8, c.tagAt.y)) + "px"; }
  }
}

function activeChanged() {
  const active = [...cursors.values()].filter(c => c.visible).map(c => c.bot.id);
  document.body.classList.toggle("agent-on", active.length > 0);
  window.dispatchEvent(new CustomEvent("spacecloud:bots", { detail: active }));
}

function cursorFor(bot) {
  let c = cursors.get(bot.id);
  if (!c) { c = new Cursor(bot); cursors.set(bot.id, c); }
  return c;
}

// ================================================================ events
function handle(ev) {
  if (!ev || typeof ev !== "object") return;
  if (ev.action === "state" && ev.bots && typeof ev.bots === "object") {   // per-bot state (cloud)
    for (const [id, st] of Object.entries(ev.bots)) handle({ ...st, action: "state", bot: st.bot || id });
    return;
  }
  if (ev.action === "state" && !(ev.visible && ev.xyz)) return;
  const bot = botOf(ev), c = cursorFor(bot);
  ev = { ...ev, botInfo: bot };
  window.dispatchEvent(new CustomEvent("spacecloud:agent", { detail: ev }));
  if (ev.action === "hide") return c.hide();
  if (ev.action === "state") {
    if (ev.visible && ev.xyz) { c.point(ev.xyz, ev); c.tip.copy(c.to); c.dur = 0.01; c.antic = 0; c.puffed = true; }   // restore quietly, no puff
    return;
  }
  if (ev.action === "point" && ev.xyz) {
    c.point(ev.xyz, ev);
    let used = false;
    if (ev.object && window.spaceViewer?.highlightObject) {
      try { used = !!window.spaceViewer.highlightObject(ev.object, { ...ev, color: bot.color }); } catch (e) { console.warn(e); }
    }
    if (used) {
      if (highlightOwner && highlightOwner !== c) highlightOwner.boxHidden = false;   // previous bot gets its outline back
      highlightOwner = c; c.boxHidden = true;
    } else if (highlightOwner === c) { highlightOwner = null; window.spaceViewer?.clearHighlight?.(); }
    // bring the target into view, keeping the other bots' targets in frame too
    const all = [...cursors.values()].filter(o => o.visible).map(o => o.to.toArray());
    if (!ev.nofocus) try { window.spaceViewer?.focusOn?.(ev.xyz, { box: ev.box, bot: bot.id, all }); } catch (e) { console.warn(e); }
    if (ev.say !== undefined) c.pendingSay = { t: ev.say, hold: ev.hold, at: now() + Math.min(c.dur * 0.55, 0.8) };
    return;
  }
  if (ev.action === "mood") { c.mood = ev.mood || "happy"; c.lastAct = now(); if (c.mood === "wow" && c.landed) c.landed = now(); return; }
  if (ev.action === "say") {
    if (!c.has || !c.root.visible || c.hiding) {   // talk before any pointing: hover in the room, bots side by side
      const b = sceneInfo?.bounds, k = [...cursors.keys()].indexOf(bot.id);
      const cx = b ? (b.min[0] + b.max[0]) / 2 : 0, cz = b ? (b.min[2] + b.max[2]) / 2 : 0, y = b ? sceneInfo.floor_y + 1.4 : 0;
      c.point([cx + (k - 1) * 0.6, y, cz], { ...ev, _idle: true });
    }
    c.say(ev.say, ev.hold);
  }
}

// ================================================================ per-frame update (runs inside the viewer's render)
let lastFrame = -1, theScene = null, lastSceneSeen = 0;
function attach(r, scene, camera) {
  renderer = r; cam = camera;
  const t = now();
  if (theScene !== scene && (!theScene || t - lastSceneSeen > 1)) theScene = scene;
  if (theScene !== scene) return;
  lastSceneSeen = t;
  if (world.parent !== scene) scene.add(world);
  if (t !== lastFrame) {
    lastFrame = t;
    for (const c of cursors.values()) c.update(r, t);
    layoutAll();
  }
  world.updateMatrixWorld(true);   // the renderer already updated world matrices for this frame
}
// three's WebGLRenderer defines render() per instance, so hook Scene.onBeforeRender (called once per render(), on the prototype)
const sceneProto = THREE.Scene.prototype, origBefore = sceneProto.onBeforeRender;
sceneProto.onBeforeRender = function (r, scene, camera, target) {
  try { if (camera && camera.isPerspectiveCamera && !target && scene.children.length) attach(r, scene, camera); }
  catch (e) { console.warn("[agent]", e); }
  return origBefore.apply(this, arguments);
};
// viewers that render with another copy of three can hand their scene over instead
setInterval(() => {
  const v = window.spaceViewer;
  if (v?.scene && v?.camera && v?.renderer && (now() - lastSceneSeen > 0.5)) attach(v.renderer, v.scene, v.camera);
}, 1000);

// speech bubble text runs on its own clock, so a slow or paused render loop never stalls the words
setInterval(() => {
  const n = now();
  for (const c of cursors.values()) {
    if (c.pendingSay && n >= c.pendingSay.at) { c.say(c.pendingSay.t, c.pendingSay.hold); c.pendingSay = null; }
    if (!c.bubbleOn) continue;
    const total = [...c.text].length;
    const want = Math.min(total, Math.floor((n - c.typeT) * 34));
    if (want !== c.typed) { c.typed = want; c.renderBubble(); }
    if (c.typed >= total && c.sayUntil === Infinity) c.sayUntil = n + 2.6 + total * 0.045 + (c.hold || 0);   // + the action's "hold"
    if (n > c.sayUntil) { c.bubbleOn = false; c.bubble.classList.remove("on"); }
  }
}, 30);

// ================================================================ feed (SSE on the Mac server, short polling on the Worker)
let seq = 0, pollTimer = 0, polling = false;
async function pollOnce() {
  if (polling) return; polling = true;
  try {
    const j = await (await fetch(`${SpaceAPI.agentUrl(SID, "/events")}?after=${seq}&wait=0`)).json();
    for (const e of j.events || []) { if (e.seq > seq) { handle(e); seq = e.seq; } }
    if (j.seq != null && j.seq < seq) seq = j.seq;   // server restarted: follow its counter
  } catch { /* offline: try again next tick */ }
  polling = false;
}
function schedulePoll(ms) { clearTimeout(pollTimer); pollTimer = setTimeout(async () => { if (!document.hidden) await pollOnce(); schedulePoll(1500); }, ms); }

async function connect() {
  const kind = await SpaceAPI.detect(SID);
  SpaceAPI.scene(SID).then(j => { sceneInfo = j; }).catch(() => {});
  if (SpaceAPI.transport() === "sse") {
    const es = new EventSource(SpaceAPI.agentUrl(SID, "/stream"));
    es.addEventListener("agent", (m) => { try { const e = JSON.parse(m.data); if (e.seq) seq = Math.max(seq, e.seq); handle(e); } catch (e) { console.warn("[agent]", e); } });
    return;
  }
  try {   // current state first, then only what happens from now on
    const st = await (await fetch(SpaceAPI.agentUrl(SID))).json();
    seq = st.seq || 0;
    handle({ ...st, action: "state" });
  } catch { }
  schedulePoll(kind === "v1" ? 300 : 0);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) schedulePoll(0); });
}
if (SID && !window.SPACE_AGENT_NO_FEED) connect();

window.spaceAgent = {
  handle, bots: BOTS, api: SpaceAPI, poke: () => schedulePoll(0),
  point: (xyz, ev = {}) => handle({ action: "point", xyz, ...ev }),
  say: (t, bot) => handle({ action: "say", say: t, bot }),
  hide: (bot) => bot ? handle({ action: "hide", bot }) : [...cursors.values()].forEach(c => c.hide()),
  get active() { return [...cursors.values()].filter(c => c.visible).map(c => c.bot.id); },
};
