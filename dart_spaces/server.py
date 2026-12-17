"""dart-spaces HTTP server: host your own 3D spaces (room scans) and open them in the browser.

Pages
  GET  /                         your spaces (visitors see only "listed" ones)
  GET  /new                      make a space from your phone: upload a .spacehd (Dart app) or a .ply, or make the demo room
  GET  /s/<id>                   the 3D viewer (points / mesh / textured, objects, the Dart cursor, layers, notes and questions)
Spaces (JSON; owner = this machine, or the owner token: header "Authorization: Bearer <token>", or ?t=<token> once in a browser)
  GET  /api/spaces                               list
  POST /api/spaces                               body = .spacehd or .ply bytes, headers X-Space-Name, X-Up (y|z)   [owner]
  POST /api/spaces/demo                          make the demo room                                                [owner]
  GET  /api/spaces/<id>                          status {id, name, state, progress, message, objects, visibility, url}
  POST /api/spaces/<id>                          {name?, visibility?: unlisted|listed}                             [owner]
  POST /api/spaces/<id>/delete                   moves it to DATA/.trash                                           [owner]
  GET  /api/spaces/<id>/detections.json | /points.bin | /file/<path of the scan>
  POST /api/spaces/<id>/objects/<oid>            {label?, delete?: true}                                           [owner]
Layers (things saved into the room)
  GET  /api/spaces/<id>/layers                   {layers:[{id, name, description, visible, items:[...]}], version}
  POST /api/spaces/<id>/layers                   {name, description?, visible?}                                   [owner]
  POST /api/spaces/<id>/layers/<lid>             {name?, description?, visible?}  ·  /layers/<lid>/delete         [owner]
  POST /api/spaces/<id>/layers/<lid>/items       {kind: note|label|image|link|model|box, text?, url?, asset?, object?, xyz?,
                                                  size?, color?, scale?, yaw?}  (layer "saved" is made on first use)    [owner]
  POST /api/spaces/<id>/layers/<lid>/items/<iid> same fields to change it  ·  /items/<iid>/delete                  [owner]
  POST /api/spaces/<id>/assets                   raw file bytes, header X-Name -> {asset, url}                     [owner]
  GET  /api/spaces/<id>/assets/<name>
Notes and questions (anyone with the link can ask; the owner or their agent answers)
  GET  /api/spaces/<id>/comments                 {items:[{id, text, kind: note|question, author, object?, xyz?, created, answer?}]}
  POST /api/spaces/<id>/comments                 {text <= 500, author?, object?, xyz?, kind?}   (10 a minute per visitor)
  POST /api/spaces/<id>/comments/<cid>/answer    {text, by?, say?: true -> the cursor says it live}               [owner]
  POST /api/spaces/<id>/comments/<cid>/delete                                                                      [owner]
  GET  /api/questions?open=1                     questions across all spaces                                       [owner]
Sharing
  GET  /api/share                                {public_url | null}
  POST /api/share                                start a public link (Cloudflare quick tunnel, no account) -> {public_url} [owner]
Plus the agent cursor (/api/spaces/<id>/agent..., /a/<id>) and pins from the vendored SpaceCloud modules.
"""
from __future__ import annotations
import hmac, ipaddress, json, os, queue, re, secrets, shutil, socket, subprocess, sys, threading, time, uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from . import formats

PKG = Path(__file__).resolve().parent
VENDOR, WEB = PKG / "vendor", PKG / "web"
sys.path.insert(0, str(VENDOR))   # agent_api.py, objtask_api.py (copied from SpaceCloud by scripts/sync_viewer.sh)

DATA = Path(os.environ.get("DART_DATA", Path.home() / "dart-spaces"))
PORT = int(os.environ.get("DART_PORT", "8765"))
HOST = os.environ.get("DART_HOST", "0.0.0.0")
MAX_UPLOAD = int(os.environ.get("DART_MAX_UPLOAD_MB", "3000")) * 1_000_000
ID_RE = re.compile(r"^[a-z0-9]{10}$")
SID = r"([a-z0-9]{10})"
EXTRA_GET: list = []
EXTRA_POST: list = []
jobs: "queue.Queue[str]" = queue.Queue()
lock = threading.Lock()
SHARE = {"url": os.environ.get("DART_PUBLIC_URL", "").rstrip("/") or None, "proc": None}
_rate: dict = {}


# ---------------------------------------------------------------- token + storage
def token() -> str:
    t = os.environ.get("DART_TOKEN")
    if t: return t
    f = DATA / ".token"
    if not f.exists():
        DATA.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_urlsafe(18)); f.chmod(0o600)
    return f.read_text().strip()


def sdir(sid) -> Path: return DATA / sid
def read_json(f: Path, default):
    try: return json.loads(f.read_text())
    except Exception: return default
def write_json(f: Path, obj):
    tmp = f.with_suffix(f.suffix + ".tmp"); tmp.write_text(json.dumps(obj, indent=1)); tmp.replace(f)


def read_status(sid):
    if not ID_RE.match(sid or ""): return None
    return read_json(sdir(sid) / "status.json", None)


def write_status(sid, **kw):
    with lock:
        s = read_status(sid) or {"id": sid, "visibility": "unlisted"}
        s.update(kw, updated=time.time()); write_json(sdir(sid) / "status.json", s)
    return s


def points_bin(scan: Path, cap=350_000) -> bytes:
    return formats.points_bin(scan, cap)


def lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ips.append(s.getsockname()[0]); s.close()
    except Exception: pass
    return [i for i in ips if not i.startswith("127.")]


def base_url():
    return SHARE["url"] or f"http://localhost:{PORT}"


# ---------------------------------------------------------------- processing (import runs in the background, uploads can be big)
def process(sid):
    d = sdir(sid); scan = d / "scan"
    try:
        up = next(d.glob("upload.*"), None)
        if up:
            write_status(sid, state="processing", progress=0.1, message="unpacking")
            kind = up.suffix.lstrip(".")
            if kind == "spacehd": formats.unpack_spacehd(up, scan)
            elif kind == "ply": formats.import_ply(up, scan, up=(read_status(sid) or {}).get("up", "y"))
            up.unlink(missing_ok=True)
        elif (read_status(sid) or {}).get("source") == "demo":
            formats.make_demo(scan)
        n = formats.objects_to_detections(scan)
        write_status(sid, state="done", progress=1.0, message=f"{n} objects" if n else "ready", objects=n)
    except Exception as e:
        write_status(sid, state="failed", message=str(e)[:300])
        print(f"[dart] {sid} failed: {e}", file=sys.stderr, flush=True)


def worker():
    while True:
        sid = jobs.get()
        try: process(sid)
        except Exception as e: print("[dart] worker:", e, file=sys.stderr, flush=True)


def new_space(name, **kw) -> str:
    sid = uuid.uuid4().hex[:10]
    sdir(sid).mkdir(parents=True)
    write_status(sid, id=sid, name=formats.safe_name(name), created=time.time(), state="queued", progress=0.0,
                 message="waiting", visibility="unlisted", **kw)
    return sid


# ---------------------------------------------------------------- layers / comments
def layers_of(sid): return read_json(sdir(sid) / "layers.json", {"version": 0, "layers": []})
def save_layers(sid, L): L["version"] = L.get("version", 0) + 1; write_json(sdir(sid) / "layers.json", L); return L
def comments_of(sid): return read_json(sdir(sid) / "comments.json", [])

ITEM_KINDS = {"note", "label", "image", "link", "model", "box"}
ITEM_KEYS = {"kind", "text", "url", "asset", "object", "xyz", "size", "color", "scale", "yaw", "title", "site", "image"}


def clean_item(b: dict, old: dict | None = None) -> dict:
    it = dict(old or {})
    for k in ITEM_KEYS & set(b):
        it[k] = b[k]
    if it.get("kind") not in ITEM_KINDS: raise ValueError(f"kind must be one of {sorted(ITEM_KINDS)}")
    for k in ("xyz", "size"):
        if it.get(k) is not None:
            v = it[k]
            if not (isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v)): raise ValueError(f"{k} must be [x, y, z] in metres")
    if it.get("text") is not None: it["text"] = str(it["text"])[:2000]
    if it.get("url") and not re.match(r"^https?://\S+$", str(it["url"])): raise ValueError("url must be http(s)")
    if it["kind"] in ("image", "model") and not (it.get("url") or it.get("asset")): raise ValueError(f"{it['kind']} needs url or asset")
    if it["kind"] in ("note", "label") and not it.get("text"): raise ValueError(f"{it['kind']} needs text")
    if it["kind"] == "link" and not it.get("url"): raise ValueError("link needs url")
    if not (it.get("xyz") or it.get("object") is not None): it["xyz"] = None   # no anchor: floats in the middle of the room
    return it


def object_anchor(sid, q):
    """Object id or label -> top centre of its box (for items saved "on" an object)."""
    d = read_json(sdir(sid) / "scan" / "detections.json", {"objects": []})
    s = str(q).lower()
    for o in d.get("objects", []):
        if str(o.get("id")) == s or str(o.get("label", "")).lower() == s:
            c, z = o["center"], o["size"]; return [c[0], c[1] + z[1] / 2, c[2]]
    return None


# ---------------------------------------------------------------- public link (Cloudflare quick tunnel)
def start_share() -> str:
    if SHARE["url"]: return SHARE["url"]
    exe = shutil.which("cloudflared")
    if not exe:
        raise RuntimeError("cloudflared is not installed. Install it (macOS: brew install cloudflared; Linux: see "
                           "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) "
                           "or set DART_PUBLIC_URL to your own https address.")
    cfg = DATA / ".cloudflared-quick.yml"      # own config: an existing ~/.cloudflared/config.yml would break quick tunnels
    cfg.write_text("no-autoupdate: true\n")
    p = subprocess.Popen([exe, "tunnel", "--config", str(cfg), "--url", f"http://127.0.0.1:{PORT}"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    SHARE["proc"] = p
    t_end = time.time() + 40
    for line in p.stdout:
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
        if m:
            SHARE["url"] = m.group(0)
            threading.Thread(target=lambda: [None for _ in p.stdout], daemon=True).start()   # keep draining its log
            (DATA / ".public_url").write_text(SHARE["url"])
            return SHARE["url"]
        if time.time() > t_end: break
    p.terminate(); SHARE["proc"] = None
    raise RuntimeError("cloudflared did not hand out a public address (no internet, or Cloudflare refused the quick tunnel)")


# ---------------------------------------------------------------- HTTP
def _viewer_html() -> str:
    f = VENDOR / "viewer.html"
    html = f.read_text() if f.exists() else "<p>viewer missing: run scripts/sync_viewer.sh</p>"
    inject = '<script type="module" src="/dart/layers.js"></script>'
    return html.replace("</body>", inject + "\n</body>") if "</body>" in html else html + inject


class H(BaseHTTPRequestHandler):
    server_version = "dart-spaces/0.1"
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *a):
        if os.environ.get("DART_QUIET") != "1": print("[dart]", self.address_string(), fmt % a, flush=True)

    # --- helpers
    def send(self, code, body: bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)

    def js(self, obj, code=200): self.send(code, json.dumps(obj).encode())
    def html(self, s, extra=None): self.send(200, s.encode(), "text/html; charset=utf-8", extra)

    def body(self, cap=256_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > cap: raise ValueError("too large")
        try: return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError: raise ValueError("body must be JSON")

    def query(self): return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def visitor(self) -> str:
        return (self.headers.get("Cf-Connecting-Ip") or self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def is_owner(self) -> bool:
        got = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip() or self.headers.get("X-Dart-Token") or ""
        if not got:
            ck = self.headers.get("Cookie") or ""
            m = re.search(r"(?:^|;\s*)dart_token=([^;]+)", ck); got = m.group(1) if m else ""
        if got and hmac.compare_digest(got, token()): return True
        # this machine, not through a tunnel or proxy. Once a public address is active (quick tunnel or DART_PUBLIC_URL),
        # a reverse proxy on this machine may forward visitors without any proxy headers, so only the token counts then.
        if SHARE["url"] or os.environ.get("DART_TRUST_LOCAL") == "0": return False
        try: local = ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError: local = False
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        proxied = any(self.headers.get(h) for h in ("Cf-Connecting-Ip", "X-Forwarded-For", "Cf-Ray", "X-Real-Ip"))
        return local and not proxied and host in ("localhost", "127.0.0.1", "::1")

    def owner_only(self) -> bool:
        if self.is_owner(): return True
        self.js({"error": "owner only: send the owner token (Authorization: Bearer <token>; `dart-spaces token` prints it)"}, 403)
        return False

    def public(self, s):
        s = dict(s); s["url"] = f"{base_url()}/s/{s['id']}"; s.pop("up", None); return s

    def static(self, f: Path, ctype):
        if not f.is_file(): return self.js({"error": "not found"}, 404)
        self.send(200, f.read_bytes(), ctype, {"Cache-Control": "no-cache"})

    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in (("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
                     ("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Dart-Token, X-Space-Name, X-Name, X-Up, X-Object, X-Xyz, X-Agent-Token")):
            self.send_header(k, v)
        self.end_headers()

    def do_HEAD(self): self.do_GET()

    # --- GET
    def do_GET(self):
        try: return self._get()
        except (BrokenPipeError, ConnectionResetError): pass
        except Exception as e:
            print("[dart] GET error:", repr(e), file=sys.stderr, flush=True)
            try: self.js({"error": str(e)[:200]}, 500)
            except Exception: pass

    def _get(self):
        p = urlparse(self.path).path.rstrip("/")
        q = self.query()
        set_ck = None
        if q.get("t") and hmac.compare_digest(q["t"], token()):   # owner opens a link with ?t=<token> once (e.g. on the phone)
            set_ck = {"Set-Cookie": f"dart_token={q['t']}; Path=/; Max-Age=31536000; SameSite=Lax; HttpOnly"}
        owner = self.is_owner() or bool(set_ck)
        if p in ("", "/index.html"):
            items = self.list_spaces(owner)
            html = (WEB / "home.html").read_text().replace("__SPACES__", json.dumps(items).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")).replace("__OWNER__", "true" if owner else "false")
            return self.html(html, set_ck)
        if p == "/new":
            return self.html((WEB / "new.html").read_text().replace("__OWNER__", "true" if owner else "false"), set_ck)
        if p == "/healthz": return self.js({"ok": True, "spaces": len(self.list_spaces(True)), "public_url": SHARE["url"]})
        if p.startswith("/dart/") and re.match(r"^/dart/[a-z0-9_-]+\.(js|css|svg)$", p):
            ext = p.rsplit(".", 1)[1]
            return self.static(WEB / p.removeprefix("/dart/"), {"js": "text/javascript", "css": "text/css", "svg": "image/svg+xml"}[ext] + "; charset=utf-8")
        if p == "/web-loaders/loaders.js": return self.static(VENDOR / "loaders.js", "text/javascript; charset=utf-8")
        if p == "/api/spaces": return self.js(self.list_spaces(owner))
        if p == "/api/share": return self.js({"public_url": SHARE["url"]})
        if p == "/api/questions":
            if not self.owner_only(): return
            out = []
            for s in self.list_spaces(True):
                for c in comments_of(s["id"]):
                    if c.get("kind") == "question" and (q.get("open") != "1" or not c.get("answer")):
                        out.append({**c, "space": s["id"], "space_name": s.get("name")})
            return self.js({"items": sorted(out, key=lambda c: c.get("created", 0))})
        m = re.match(rf"^/api/spaces/{SID}(/detections\.json|/points\.bin|/layers|/comments)?$", p)
        if m:
            sid, sub = m.groups(); s = read_status(sid)
            if not s: return self.js({"error": "no such space"}, 404)
            scan = sdir(sid) / "scan"
            if not sub: return self.js(self.public(s))
            if sub == "/detections.json":
                f = scan / "detections.json"
                return self.send(200, f.read_bytes()) if f.exists() else self.js({"objects": []})
            if sub == "/points.bin": return self.send(200, points_bin(scan), "application/octet-stream")
            if sub == "/layers": return self.js(layers_of(sid))
            if sub == "/comments": return self.js({"items": comments_of(sid)})
        m = re.match(rf"^/api/spaces/{SID}/file/([A-Za-z0-9_./-]+)$", p)
        if m and ".." not in m.group(2):
            root = (sdir(m.group(1)) / "scan").resolve(); f = (root / m.group(2)).resolve()
            if f.is_file() and str(f).startswith(str(root)):
                ctype = {".json": "application/json", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(f.suffix.lower(), "application/octet-stream")
                return self.send(200, f.read_bytes(), ctype, {"Cache-Control": "max-age=3600"})
            return self.js({"error": "no such file"}, 404)
        m = re.match(rf"^/api/spaces/{SID}/assets/([A-Za-z0-9_.-]+)$", p)
        if m:
            f = sdir(m.group(1)) / "assets" / m.group(2)
            ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
                     ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".json": "application/json"}.get(f.suffix.lower(), "application/octet-stream")
            return self.static(f, ctype)
        for rx, fn in EXTRA_GET:
            m = re.match(rx, p)
            if m: return fn(self, m)
        m = re.match(rf"^/s/{SID}$", p)
        if m and read_status(m.group(1)):
            return self.html(_viewer_html().replace("__SID__", m.group(1)), set_ck)
        self.js({"error": "not found"}, 404)

    def list_spaces(self, owner):
        if not DATA.exists(): return []
        items = [read_status(d.name) for d in sorted(DATA.iterdir(), key=lambda d: -d.stat().st_mtime) if ID_RE.match(d.name)]
        return [self.public(s) for s in items if s and (owner or s.get("visibility") == "listed")]

    # --- POST
    def do_POST(self):
        try: return self._post()
        except ValueError as e: self.js({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError): pass
        except Exception as e:
            print("[dart] POST error:", repr(e), file=sys.stderr, flush=True)
            try: self.js({"error": str(e)[:200]}, 500)
            except Exception: pass

    def _post(self):
        p = urlparse(self.path).path.rstrip("/")
        # visitors may only leave notes / questions; everything else is the owner's
        m = re.match(rf"^/api/spaces/{SID}/comments$", p)
        if m: return self.post_comment(m.group(1))
        if not self.owner_only(): return
        if p == "/api/spaces": return self.upload()
        if p == "/api/spaces/demo":
            b = self.body(); sid = new_space(b.get("name") or "Demo living room", source="demo"); jobs.put(sid)
            return self.js(self.public(read_status(sid)), 201)
        if p == "/api/share":
            try: return self.js({"public_url": start_share()})
            except RuntimeError as e: return self.js({"error": str(e)}, 503)
        m = re.match(rf"^/api/spaces/{SID}(?:/(delete|layers|assets))?$", p)
        if m:
            sid, sub = m.groups()
            if not read_status(sid): return self.js({"error": "no such space"}, 404)
            if not sub:
                b = self.body(); kw = {}
                if "name" in b: kw["name"] = formats.safe_name(b["name"])
                if "visibility" in b:
                    if b["visibility"] not in ("unlisted", "listed"): raise ValueError("visibility: unlisted | listed")
                    kw["visibility"] = b["visibility"]
                return self.js(self.public(write_status(sid, **kw)))
            if sub == "delete":
                trash = DATA / ".trash"; trash.mkdir(exist_ok=True)
                shutil.move(str(sdir(sid)), str(trash / f"{sid}-{int(time.time())}"))
                return self.js({"deleted": sid})
            if sub == "layers":
                b = self.body(); name = formats.safe_name(b.get("name") or "layer", 60)
                with lock:
                    L = layers_of(sid)
                    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "layer"; lid = base; k = 2
                    while any(l["id"] == lid for l in L["layers"]): lid = f"{base}-{k}"; k += 1
                    layer = {"id": lid, "name": name, "description": str(b.get("description") or "")[:500], "visible": b.get("visible", True) is not False,
                             "created": time.time(), "items": []}
                    L["layers"].append(layer); save_layers(sid, L)
                return self.js(layer, 201)
            if sub == "assets": return self.post_asset(sid)
        m = re.match(rf"^/api/spaces/{SID}/layers/([a-z0-9-]+)(?:/(delete|items)(?:/([a-f0-9]{{8}})(/delete)?)?)?$", p)
        if m: return self.post_layer(*m.groups())
        m = re.match(rf"^/api/spaces/{SID}/comments/([a-f0-9]{{8}})/(answer|delete)$", p)
        if m: return self.post_answer(*m.groups())
        m = re.match(rf"^/api/spaces/{SID}/objects/([A-Za-z0-9_ -]+)$", p)
        if m: return self.post_object(*m.groups())
        for rx, fn in EXTRA_POST:
            mm = re.match(rx, p)
            if mm: return fn(self, mm)
        self.js({"error": "not found"}, 404)

    def upload(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_UPLOAD: return self.js({"error": f"size must be 1 byte .. {MAX_UPLOAD // 1_000_000} MB"}, 413)
        head = self.rfile.read(min(n, 4096))
        kind = formats.sniff(head, self.headers.get("X-Name") or "")
        up = (self.headers.get("X-Up") or "y").lower()
        sid = new_space(self.headers.get("X-Space-Name") or "space", source=kind, up="z" if up == "z" else "y")
        with open(sdir(sid) / f"upload.{kind}", "wb") as f:
            f.write(head); left = n - len(head)
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk: break
                f.write(chunk); left -= len(chunk)
        if left > 0:
            shutil.rmtree(sdir(sid), ignore_errors=True); return self.js({"error": "upload cut short"}, 400)
        write_status(sid, message="in line")
        jobs.put(sid)
        self.js(self.public(read_status(sid)), 201)

    def post_asset(self, sid):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 200_000_000: return self.js({"error": "asset must be 1 byte .. 200 MB"}, 413)
        name = re.sub(r"[^A-Za-z0-9_.-]+", "-", (self.headers.get("X-Name") or "file.bin"))[-60:].lstrip(".") or "file.bin"
        if not re.search(r"\.(png|jpe?g|webp|gif|glb|gltf|json)$", name, re.I): return self.js({"error": "assets: png, jpg, webp, gif, glb, gltf"}, 400)
        a = sdir(sid) / "assets"; a.mkdir(exist_ok=True)
        fn = f"{uuid.uuid4().hex[:8]}-{name}"
        with open(a / fn, "wb") as f:
            left = n
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk: break
                f.write(chunk); left -= len(chunk)
        return self.js({"asset": fn, "url": f"{base_url()}/api/spaces/{sid}/assets/{fn}"}, 201)

    def post_layer(self, sid, lid, op, iid, idel):
        if not read_status(sid): return self.js({"error": "no such space"}, 404)
        b = {} if (op == "delete" or idel) else self.body()
        with lock:
            L = layers_of(sid)
            layer = next((l for l in L["layers"] if l["id"] == lid), None)
            if layer is None:
                if op == "items" and not iid and lid == "saved":   # the default layer appears on first save
                    layer = {"id": "saved", "name": "Saved", "description": "", "visible": True, "created": time.time(), "items": []}
                    L["layers"].append(layer)
                else: return self.js({"error": "no such layer"}, 404)
            if op is None:
                for k in ("name", "description"):
                    if k in b: layer[k] = str(b[k])[:500]
                if "visible" in b: layer["visible"] = bool(b["visible"])
                save_layers(sid, L); return self.js(layer)
            if op == "delete":
                L["layers"].remove(layer); save_layers(sid, L); return self.js({"deleted": lid})
            if not iid:
                it = clean_item(b)
                if it["kind"] == "link" and not it.get("title"):
                    try:
                        import objtask_api; it.update({k: v for k, v in objtask_api.link_preview(it["url"]).items() if k in ("title", "site", "image")})
                    except Exception: pass
                it.update(id=uuid.uuid4().hex[:8], created=time.time())
                if it.get("object") is not None and not it.get("xyz"): it["anchor"] = object_anchor(sid, it["object"])
                layer["items"].append(it); save_layers(sid, L); return self.js({**it, "layer": lid}, 201)
            item = next((x for x in layer["items"] if x["id"] == iid), None)
            if item is None: return self.js({"error": "no such item"}, 404)
            if idel:
                layer["items"].remove(item); save_layers(sid, L); return self.js({"deleted": iid})
            new = clean_item(b, item)
            if "object" in b and not b.get("xyz"): new["anchor"] = object_anchor(sid, new["object"])
            item.clear(); item.update(new); save_layers(sid, L); return self.js({**item, "layer": lid})

    def post_comment(self, sid):
        if not read_status(sid): return self.js({"error": "no such space"}, 404)
        owner = self.is_owner()
        if not owner:
            who, now = self.visitor(), time.time()
            hits = [t for t in _rate.get(who, []) if now - t < 60]
            if len(hits) >= 10: return self.js({"error": "slow down: 10 a minute"}, 429)
            _rate[who] = hits + [now]
        b = self.body(16_000)
        text = str(b.get("text") or "").strip()
        if not text or len(text) > 500: raise ValueError("text: 1..500 characters")
        c = {"id": uuid.uuid4().hex[:8], "text": text, "author": formats.safe_name(b.get("author") or "", 40) if b.get("author") else "",
             "kind": b.get("kind") if b.get("kind") in ("note", "question") else ("question" if text.rstrip().endswith("?") else "note"),
             "created": time.time(), "state": "approved", "by_owner": owner}
        if b.get("object") is not None: c["object"] = str(b["object"])[:80]
        if isinstance(b.get("xyz"), list) and len(b["xyz"]) == 3: c["xyz"] = [float(v) for v in b["xyz"]]
        with lock:
            C = comments_of(sid); C.append(c); write_json(sdir(sid) / "comments.json", C[-500:])
        self.js(c, 201)

    def post_answer(self, sid, cid, op):
        b = {} if op == "delete" else self.body()
        with lock:
            C = comments_of(sid); c = next((x for x in C if x["id"] == cid), None)
            if not c: return self.js({"error": "no such note"}, 404)
            if op == "delete": C.remove(c)
            else:
                text = str(b.get("text") or "").strip()
                if not text: raise ValueError("text required")
                c["answer"] = {"text": text[:2000], "by": formats.safe_name(b.get("by") or "owner", 40), "at": time.time()}
            write_json(sdir(sid) / "comments.json", C)
        if op == "answer" and b.get("say", True):
            try:   # the Dart cursor flies to the question's spot and says the answer, live in every open viewer
                import agent_api
                tgt = {"xyz": c["xyz"]} if c.get("xyz") else {"object": c["object"]} if c.get("object") else None
                agent_api.do_action(sid, {"action": "point", "target": tgt, "say": c["answer"]["text"][:280]} if tgt else
                                    {"action": "say", "say": c["answer"]["text"][:280]})
            except Exception as e: print("[dart] say failed:", e, file=sys.stderr, flush=True)
        self.js(c if op == "answer" else {"deleted": cid})

    def post_object(self, sid, oid):
        b = self.body()
        f = sdir(sid) / "scan" / "detections.json"
        with lock:
            d = read_json(f, {"objects": []})
            if not (f.with_name("detections.orig.json")).exists() and f.exists(): shutil.copy(f, f.with_name("detections.orig.json"))
            objs = d.get("objects", [])
            o = next((x for x in objs if str(x.get("id")) == oid or str(x.get("label", "")).lower() == oid.lower()), None)
            if not o: return self.js({"error": "no such object"}, 404)
            if b.get("delete"): objs.remove(o)
            elif b.get("label"): o["label"] = formats.safe_name(b["label"], 60).lower()
            write_json(f, d)
        import agent_api; agent_api._scene_cache.clear() if hasattr(agent_api, "_scene_cache") else None
        write_status(sid, objects=len(objs))
        self.js({"deleted": oid} if b.get("delete") else o)


def install_extensions():
    g = globals()
    try:
        import agent_api; agent_api.install(g)      # the Dart cursor: /api/spaces/<id>/agent..., /agent.js, /a/<id>
    except Exception as e: print("[dart] agent cursor off:", e, file=sys.stderr)
    try:
        import objtask_api; objtask_api.install(g)  # pins + object tasks (tasks run `claude -p` when it is installed)
    except Exception as e: print("[dart] pins off:", e, file=sys.stderr)


def serve(port=None, host=None, data=None, quiet=False):
    global PORT, HOST, DATA
    if port: PORT = int(port)
    if host: HOST = host
    if data: DATA = Path(data).expanduser().resolve()
    if quiet: os.environ["DART_QUIET"] = "1"
    DATA.mkdir(parents=True, exist_ok=True)
    install_extensions()
    for d in DATA.iterdir():   # finish what was in progress when the server stopped
        s = read_status(d.name) if ID_RE.match(d.name) else None
        if s and s.get("state") in ("queued", "processing"): jobs.put(d.name)
    threading.Thread(target=worker, daemon=True).start()
    srv = ThreadingHTTPServer((HOST, PORT), H)
    t = token()
    print(f"\n  dart-spaces is running\n  open      http://localhost:{PORT}\n  data      {DATA}", flush=True)
    if SHARE["url"]: print(f"  public    {SHARE['url']}   (owner: open http://localhost:{PORT}/?t=<token> once; `dart-spaces token`)", flush=True)
    for ip in lan_ips(): print(f"  phone     http://{ip}:{PORT}/new?t={t}   (same Wi-Fi; the ?t= link makes that phone an owner)", flush=True)
    print(f"  share     dart-spaces share   (public https link)\n", flush=True)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        if SHARE["proc"]: SHARE["proc"].terminate()
