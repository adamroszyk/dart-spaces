"""Object tasks + pinned media for Space Cloud (local edition).

Hooked into server.py with one line (`import objtask_api; objtask_api.install(globals())`).

  POST /api/spaces/<id>/objtask        {"object": {label, id?, center, size}, "task": "describe|measure|...|custom", "prompt": "..."}
       -> {"id", "title", "text", "task", "object", "ms"}   (runs `claude -p` on this Mac; local only)
  GET  /api/spaces/<id>/pins           pinned images + links (newest last)
  POST /api/spaces/<id>/pins           JSON {"url", "object"?, "xyz"?}  -> link pin with a preview (title, description, image, site)
                                       or raw image bytes (Content-Type image/*, X-Object, X-Xyz "x,y,z", X-Name) -> image pin
  GET  /api/spaces/<id>/pins/<file>    a pinned image
  POST /api/spaces/<id>/pins/<pid>/delete
"""
from __future__ import annotations
import html, ipaddress, json, os, re, shutil, socket, subprocess, threading, time, urllib.parse, urllib.request, uuid
from pathlib import Path

SID = r"([a-z0-9]{10})"
S: dict = {}
_lock = threading.Lock()
CLAUDE = shutil.which("claude", path="/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")) or "claude"
MODEL = os.environ.get("SPACECLOUD_TASK_MODEL", "haiku")
IMG_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/heic": ".heic"}
MAX_IMG = 25_000_000

TASKS = {
    "describe": "What is it most likely, and what's notable about it (style, material, condition)? One or two short sentences.",
    "measure": "Its real size from the bounding box (W x D x H in cm, and inches) plus one practical takeaway.",
    "care": "The one or two most useful care / cleaning tips for it.",
    "shop": "Two precise search phrases to buy this exact kind of object, and a typical price range.",
    "restyle": "One concrete restyle idea that fits the rest of the room.",
    "model3d": "A compact prompt for an image/scan-to-3D generator to make a realistic model of it (shape, real size, materials, colours).",
}


def pins_dir(sid) -> Path: return S["DATA"] / sid / "pins"
def pins_file(sid) -> Path: return pins_dir(sid) / "pins.json"


def load_pins(sid) -> list:
    f = pins_file(sid)
    try: return json.loads(f.read_text()) if f.exists() else []
    except Exception: return []


def save_pins(sid, pins):
    pins_dir(sid).mkdir(parents=True, exist_ok=True)
    tmp = pins_file(sid).with_suffix(".tmp"); tmp.write_text(json.dumps(pins, indent=1)); tmp.replace(pins_file(sid))


def _scene_summary(sid) -> str:
    try:
        import agent_api
        sc = agent_api.scene(sid)
        if not sc: return ""
        pub = agent_api.public_scene(sc)
        objs = [{k: o.get(k) for k in ("id", "label", "center", "size", "on", "near") if o.get(k) is not None} for o in pub.get("objects", [])][:60]
        return json.dumps({"room": pub.get("room") or pub.get("bounds"), "objects": objs})[:9000]
    except Exception as e:
        return f"(scene unavailable: {e})"


def run_task(sid, body) -> dict:
    o = body.get("object") or {}
    label = str(o.get("label") or "the room")[:60]
    task = str(body.get("task") or "custom")
    prompt = str(body.get("prompt") or "").strip()[:1500]
    if task != "custom" and task not in TASKS: raise ValueError("unknown task")
    if task == "custom" and not prompt: raise ValueError("empty prompt")
    ask = TASKS.get(task, "") + ("\n\nUser request: " + prompt if prompt else "")
    size = o.get("size"); center = o.get("center")
    dims = f"bounding box size (m, x/y/z with y up): {size}, center: {center}" if size else ""
    pins = [p for p in load_pins(sid) if str(p.get("object")) in {str(o.get("id")), label}]
    links = [f"- {p.get('title') or p['url']} ({p['url']}): {p.get('desc', '')[:200]}" for p in pins if p.get("kind") == "link"]
    imgs = [str(pins_dir(sid) / p["file"]) for p in pins if p.get("kind") == "image"][-3:]
    ctx = "\n".join(filter(None, [
        f"Selected object: {label}. {dims}",
        "Links the user pinned to it:\n" + "\n".join(links) if links else "",
        ("Images the user pinned to it (read them with the Read tool): " + ", ".join(imgs)) if imgs else "",
        "Room scene (LiDAR scan, meters, y up): " + _scene_summary(sid),
    ]))
    system = ("You are Dart, a friendly floating cursor in the user's LiDAR-scanned room. The user picked one object and asked about it. "
              "Your reply appears in a small speech bubble next to you: plain text only (no markdown, no asterisks, no headings), "
              "at most 35 words, at most 3 short lines, warm and concrete, one fitting emoji at most. Use the real sizes given. "
              "Never claim to have done physical actions.")
    cmd = [CLAUDE, "-p", f"{ctx}\n\nTask: {ask}", "--model", MODEL, "--system-prompt", system, "--output-format", "json",
           "--no-session-persistence", "--strict-mcp-config", "--setting-sources", ""]
    cmd += ["--tools", "Read", "--allowedTools", "Read"] if imgs else ["--tools", ""]
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=150, cwd=str(pins_dir(sid) if imgs else S["DATA"]), env=env)
    if r.returncode != 0 and not r.stdout.strip(): raise RuntimeError((r.stderr or "claude failed").strip()[-300:])
    try: text = json.loads(r.stdout).get("result", "").strip()
    except Exception: text = r.stdout.strip()
    title = {"describe": "About", "measure": "Measurements", "care": "Care", "shop": "Find it", "restyle": "Restyle",
             "model3d": "3D model prompt"}.get(task, prompt[:40] or "Answer")
    res = {"id": uuid.uuid4().hex[:8], "task": task, "title": title, "prompt": prompt, "text": text or "(no answer)",
           "object": {"id": o.get("id"), "label": label}, "ms": int((time.time() - t0) * 1000)}
    with _lock:   # keep a history next to the pins
        hf = pins_dir(sid) / "tasks.jsonl"; hf.parent.mkdir(parents=True, exist_ok=True)
        with open(hf, "a") as f: f.write(json.dumps(res | {"at": time.time()}) + "\n")
    return res


# ---------------------------------------------------------------- link previews
def _public_host(host: str) -> bool:
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast: return False
        return True
    except Exception: return False


def link_preview(url: str) -> dict:
    u = urllib.parse.urlparse(url)
    out = {"site": (u.hostname or "").removeprefix("www.")}
    if u.scheme not in ("http", "https") or not u.hostname or not _public_host(u.hostname): return out
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) SpaceCloudPreview/1.0", "Accept": "text/html"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=6) as r:
            ctype = r.headers.get("Content-Type", "")
            if ctype.startswith("image/"): return out | {"image": url, "title": Path(u.path).name or out["site"]}
            raw = r.read(600_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
    except Exception: return out
    def meta(*names):
        for n in names:
            m = re.search(r'<meta[^>]+(?:property|name)=["\']' + re.escape(n) + r'["\'][^>]*content=["\']([^"\']+)', raw, re.I) or \
                re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']' + re.escape(n) + '["\']', raw, re.I)
            if m: return html.unescape(m.group(1)).strip()
        return None
    t = meta("og:title", "twitter:title") or (lambda m: html.unescape(m.group(1)).strip() if m else None)(re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S))
    img = meta("og:image", "twitter:image", "twitter:image:src")
    if img: img = urllib.parse.urljoin(url, img)
    return out | {k: v for k, v in {"title": (t or "")[:140], "desc": (meta("og:description", "description", "twitter:description") or "")[:280],
                                    "image": img, "site": meta("og:site_name") or out["site"]}.items() if v}


# ---------------------------------------------------------------- routes
def _space_ok(h, sid):
    if not (S["DATA"] / sid).is_dir(): h.js({"error": "no such space"}, 404); return False
    return True


def post_task(h, m):
    sid = m.group(1)
    if not _space_ok(h, sid): return
    n = int(h.headers.get("Content-Length") or 0)
    if n > 64_000: return h.js({"error": "too large"}, 413)
    try: body = json.loads(h.rfile.read(n) or b"{}")
    except Exception: return h.js({"error": "body must be JSON"}, 400)
    try: h.js(run_task(sid, body))
    except ValueError as e: h.js({"error": str(e)}, 400)
    except subprocess.TimeoutExpired: h.js({"error": "took too long"}, 504)
    except Exception as e: h.js({"error": str(e)[:300]}, 502)


def get_pins(h, m):
    sid = m.group(1)
    if _space_ok(h, sid): h.js({"pins": load_pins(sid)})


def get_pin_file(h, m):
    sid, name = m.group(1), m.group(2)
    f = pins_dir(sid) / name
    if not re.fullmatch(r"[a-f0-9]{12}\.(jpg|png|webp|gif|heic)", name) or not f.is_file(): return h.js({"error": "not found"}, 404)
    ext = f.suffix[1:]; ctype = {"jpg": "image/jpeg"}.get(ext, f"image/{ext}")
    h.send(200, f.read_bytes(), ctype, {"Cache-Control": "max-age=86400"})


def _anchor(h, body=None):
    body = body or {}
    obj = body.get("object", h.headers.get("X-Object"))
    xyz = body.get("xyz")
    if xyz is None and h.headers.get("X-Xyz"):
        try: xyz = [float(v) for v in h.headers["X-Xyz"].split(",")][:3]
        except ValueError: xyz = None
    if not (isinstance(xyz, list) and len(xyz) == 3 and all(isinstance(v, (int, float)) for v in xyz)): xyz = None
    return {"object": str(obj)[:80] if obj not in (None, "") else None, "xyz": [round(v, 3) for v in xyz] if xyz else None}


def post_pin(h, m):
    sid = m.group(1)
    if not _space_ok(h, sid): return
    n = int(h.headers.get("Content-Length") or 0)
    ctype = (h.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    pid = uuid.uuid4().hex[:12]
    if ctype in IMG_TYPES:
        if n <= 0 or n > MAX_IMG: return h.js({"error": "image too large (25 MB max)"}, 413)
        data = h.rfile.read(n)
        pins_dir(sid).mkdir(parents=True, exist_ok=True)
        (pins_dir(sid) / (pid + IMG_TYPES[ctype])).write_bytes(data)
        pin = {"id": pid, "kind": "image", "file": pid + IMG_TYPES[ctype], "name": (h.headers.get("X-Name") or "image")[:120],
               "at": time.time(), **_anchor(h)}
    else:
        if n > 16_000: return h.js({"error": "too large"}, 413)
        try: body = json.loads(h.rfile.read(n) or b"{}")
        except Exception: return h.js({"error": "body must be JSON"}, 400)
        url = str(body.get("url") or "").strip()
        if not re.match(r"^https?://\S+$", url) or len(url) > 2000: return h.js({"error": "not a link"}, 400)
        pin = {"id": pid, "kind": "link", "url": url, "at": time.time(), **_anchor(h, body), **link_preview(url)}
    with _lock:
        pins = load_pins(sid); pins.append(pin); save_pins(sid, pins[-200:])
    h.js(pin, 201)


def post_pin_delete(h, m):
    sid, pid = m.group(1), m.group(2)
    if not _space_ok(h, sid): return
    with _lock:
        pins = load_pins(sid); keep = [p for p in pins if p.get("id") != pid]
        for p in pins:
            if p.get("id") == pid and p.get("file"): (pins_dir(sid) / p["file"]).unlink(missing_ok=True)
        save_pins(sid, keep)
    h.js({"ok": True})


def install(g: dict):
    S.update(DATA=g["DATA"])
    g["EXTRA_GET"].extend([
        (rf"^/api/spaces/{SID}/pins$", get_pins),
        (rf"^/api/spaces/{SID}/pins/([A-Za-z0-9_.-]+)$", get_pin_file),
    ])
    g["EXTRA_POST"].extend([
        (rf"^/api/spaces/{SID}/objtask$", post_task),
        (rf"^/api/spaces/{SID}/pins$", post_pin),
        (rf"^/api/spaces/{SID}/pins/([a-f0-9]{{12}})/delete$", post_pin_delete),
    ])
