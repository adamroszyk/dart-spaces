// dart-spaces: draws the space's layers (things saved into the room) and answered questions inside the viewer.
// Loaded after viewer.html by the server; needs only window.spaceViewer {THREE, scene, camera, renderer, objects}.
// Items are anchored in the world (metres, +Y up): small cards that shrink with distance, 3D models, highlight boxes.
const SID = window.SPACE_SID || (location.pathname.match(/\/s\/([a-z0-9]{10})/) || [])[1];
const API = `/api/spaces/${SID}`;
const wait = () => new Promise(r => { const t = setInterval(() => { if (window.spaceViewer?.scene && window.spaceViewer?.camera) { clearInterval(t); r(window.spaceViewer); } }, 100); });
const V = await wait();
const { THREE, scene, camera } = V;

const css = document.createElement("style");
css.textContent = `
#dl{position:fixed;inset:0;pointer-events:none;z-index:14}
.dli{position:absolute;left:0;top:0;pointer-events:auto;transform-origin:50% 100%;max-width:200px;padding:7px 10px;border-radius:14px;color:#fff;
  font:600 12px/1.3 -apple-system,system-ui,sans-serif;background:rgba(28,26,38,.62);backdrop-filter:blur(18px) saturate(1.6);-webkit-backdrop-filter:blur(18px) saturate(1.6);
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.14),0 8px 24px rgba(0,0,0,.4);transition:opacity .25s;text-decoration:none;white-space:pre-wrap;word-break:break-word}
.dli::after{content:"";position:absolute;left:50%;bottom:-12px;width:1px;height:11px;background:linear-gradient(rgba(255,255,255,.55),transparent)}
.dli.off{opacity:0;pointer-events:none}
.dli.label{padding:4px 9px;border-radius:999px;font-size:11.5px;background:color-mix(in srgb,var(--c,#c7ff3d) 85%,transparent);color:#0b0b10}
.dli img{display:block;width:120px;max-height:120px;object-fit:cover;border-radius:9px}
.dli.image{padding:4px}
.dli.link .im{height:64px;border-radius:9px;margin-bottom:5px;background:rgba(255,255,255,.08) center/cover}
.dli small{display:block;opacity:.6;font-weight:500;margin-top:2px}
.dli.qa .q{opacity:.7;font-weight:500;margin-bottom:3px}
.dli.qa .q::before{content:"? ";color:var(--lime,#c7ff3d);font-weight:800}
#dlp{position:fixed;left:14px;top:112px;z-index:30;display:flex;flex-direction:column;gap:4px;font:600 12px -apple-system,system-ui}
#dlp button{all:unset;cursor:pointer;display:flex;align-items:center;gap:6px;padding:5px 10px;border-radius:999px;color:#fff;
  background:rgba(28,26,38,.6);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);box-shadow:inset 0 0 0 1px rgba(255,255,255,.12)}
#dlp button i{width:8px;height:8px;border-radius:50%;background:#c7ff3d;box-shadow:0 0 0 1.5px rgba(0,0,0,.3)}
#dlp button.hid{opacity:.45} #dlp button.hid i{background:transparent;box-shadow:inset 0 0 0 1.5px #fff8}
@media (max-width:640px){#dlp{top:96px}}`;
document.head.appendChild(css);
const L = document.createElement("div"); L.id = "dl"; document.body.appendChild(L);
const P = document.createElement("div"); P.id = "dlp"; document.body.appendChild(P);
const group = new THREE.Group(); group.name = "dartLayers"; scene.add(group);

let data = { version: -1, layers: [] }, qa = [], hidden = new Set(JSON.parse(localStorage.getItem(`dl:${SID}`) || "[]"));
let cards = [];           // {el, at: Vector3}
const models = new Map(); // item id -> Object3D

function anchorOf(it) {
  if (it.xyz) return new THREE.Vector3(...it.xyz);
  if (it.object != null) {
    const s = String(it.object).toLowerCase();
    const o = (V.objects || []).find(o => String(o.id) === s || String(o.label).toLowerCase() === s);
    if (o) return new THREE.Vector3(o.center[0], o.center[1] + o.size[1] / 2, o.center[2]);
    if (it.anchor) return new THREE.Vector3(...it.anchor);
  }
  const b = new THREE.Box3().setFromObject(scene.children.find(c => c.isPoints) || group);   // middle of the room, eye height
  const c = b.isEmpty() ? new THREE.Vector3(0, 1.4, 0) : b.getCenter(new THREE.Vector3()); c.y = b.isEmpty() ? 1.4 : b.min.y + 1.4; return c;
}
const assetUrl = it => it.asset ? `${API}/assets/${it.asset}` : it.url;

function card(it, layer) {
  const link = it.kind === "link";
  const el = document.createElement(link ? "a" : "div");
  el.className = `dli ${it.kind}`;
  if (it.color) el.style.setProperty("--c", it.color);
  if (link) {
    el.href = it.url; el.target = "_blank"; el.rel = "noopener";
    if (it.image) { const im = document.createElement("div"); im.className = "im"; im.style.backgroundImage = `url("${String(it.image).replace(/"/g, "%22")}")`; el.appendChild(im); }
    el.append(it.title || it.text || it.url); const s = document.createElement("small"); s.textContent = "🔗 " + (it.site || new URL(it.url).hostname); el.appendChild(s);
  } else if (it.kind === "image") {
    const im = new Image(); im.src = assetUrl(it); im.alt = it.text || ""; el.appendChild(im); el.onclick = () => window.open(im.src, "_blank");
    if (it.text) { const s = document.createElement("small"); s.textContent = it.text; el.appendChild(s); }
  } else el.textContent = it.text;
  el.title = layer.name;
  L.appendChild(el);
  return el;
}

let gltf = null;
async function model(it) {
  gltf ??= (await import("three/addons/loaders/GLTFLoader.js")).GLTFLoader;
  const g = await new gltf().loadAsync(assetUrl(it));
  const o = g.scene; o.position.copy(anchorOf(it)); o.scale.setScalar(it.scale || 1); o.rotation.y = it.yaw || 0;
  return o;
}

function box(it) {
  const s = it.size || [0.4, 0.4, 0.4], c = new THREE.Color(it.color || "#c7ff3d");
  const g = new THREE.Group();
  g.add(new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(...s)), new THREE.LineBasicMaterial({ color: c, transparent: true, opacity: .9 })));
  g.add(new THREE.Mesh(new THREE.BoxGeometry(...s), new THREE.MeshBasicMaterial({ color: c, transparent: true, opacity: .08, depthWrite: false })));
  g.position.copy(anchorOf(it)); return g;
}

async function rebuild() {
  L.innerHTML = ""; cards = [];
  for (const o of models.values()) group.remove(o);
  const keep = new Map();
  for (const layer of data.layers) {
    const on = layer.visible !== false && !hidden.has(layer.id);
    for (const it of layer.items) {
      if (!on) continue;
      if (it.kind === "model") {
        let o = models.get(it.id + it.created);
        if (!o) { try { o = await model(it); } catch (e) { console.warn("[layers] model", e); continue; } }
        group.add(o); keep.set(it.id + it.created, o);
      } else if (it.kind === "box") { const o = box(it); group.add(o); keep.set(it.id, o); }
      else cards.push({ el: card(it, layer), at: anchorOf(it) });
    }
  }
  models.clear(); keep.forEach((v, k) => models.set(k, v));
  for (const c of qa) {   // answered questions: question + answer, where it was asked
    const el = document.createElement("div"); el.className = "dli qa";
    const q = document.createElement("div"); q.className = "q"; q.textContent = c.text; el.appendChild(q); el.append(c.answer.text);
    L.appendChild(el); cards.push({ el, at: anchorOf({ xyz: c.xyz, object: c.object }).add(new THREE.Vector3(0.35, 0.55, 0)) });
  }
  renderPanel();
}

function renderPanel() {
  P.innerHTML = "";
  for (const layer of data.layers) {
    if (!layer.items.length && layer.visible !== false) continue;
    const b = document.createElement("button");
    b.className = hidden.has(layer.id) || layer.visible === false ? "hid" : "";
    b.innerHTML = "<i></i><span></span>"; b.children[1].textContent = `${layer.name} · ${layer.items.length}`;
    b.title = layer.description || "show / hide this layer";
    b.onclick = () => { hidden.has(layer.id) ? hidden.delete(layer.id) : hidden.add(layer.id); localStorage.setItem(`dl:${SID}`, JSON.stringify([...hidden])); rebuild(); };
    P.appendChild(b);
  }
}

const v = new THREE.Vector3();
function place() {
  const W = innerWidth, H = innerHeight;
  for (const c of cards) {
    v.copy(c.at); const d = camera.position.distanceTo(v); v.project(camera);
    const off = v.z > 1 || Math.abs(v.x) > 1.15 || Math.abs(v.y) > 1.15 || d > 12;
    c.el.classList.toggle("off", off); if (off) continue;
    const k = Math.min(1, Math.max(0.45, 1.8 / d));     // a card is ~1 at 1.8 m and shrinks with distance, like a thing in the room
    c.el.style.transform = `translate(${((v.x + 1) / 2 * W).toFixed(1)}px,${((1 - v.y) / 2 * H).toFixed(1)}px) translate(-50%,calc(-100% - 12px)) scale(${k.toFixed(3)})`;
    c.el.style.zIndex = String(1000 - Math.round(d * 40));
  }
  requestAnimationFrame(place);
}
requestAnimationFrame(place);

async function poll() {
  try {
    const [l, c] = await Promise.all([fetch(`${API}/layers`, { cache: "no-store" }).then(r => r.json()), fetch(`${API}/comments`, { cache: "no-store" }).then(r => r.json())]);
    const answered = (c.items || []).filter(x => x.answer);
    if (l.version !== data.version || answered.length !== qa.length || answered.some((x, i) => x.answer.at !== qa[i]?.answer.at)) {
      data = l; qa = answered; await rebuild();
    }
  } catch (e) { /* offline: next tick */ }
  setTimeout(poll, document.hidden ? 8000 : 2500);
}
addEventListener("space:objects", () => rebuild());
poll();
window.dartLayers = { get data() { return data; }, refresh: poll };
