"""Agent cursor for Space Cloud: an AI (or a human) points at things in a scanned room and talks.

Hooked into server.py with one line (`import agent_api; agent_api.install(globals())`). See AGENT.md.

  POST /api/spaces/<id>/agent          one action or a list of them:
       {"action":"point", "target":{"object":"sofa"} | {"object":"sofa-2"} | {"xyz":[x,y,z]} | {"grid":{"x":0..1,"y":0..1,"layer":0..6}},
        "say":"text", "mood":"happy|curious|wow|thinking", "hold": seconds}
       {"action":"say", "say":"text"}     {"action":"hide"}
       -> {"seq", "eta" (seconds until the glide + reading is over), "resolved": {...}}
  GET  /api/spaces/<id>/agent          current cursor state (+ last seq)
  GET  /api/spaces/<id>/agent/stream   Server-Sent Events, one `agent` event per action (current state first)
  GET  /api/spaces/<id>/agent/events?after=<seq>&wait=<s>   long-poll alternative to the stream
  GET  /api/spaces/<id>/agent/scene    compact scene for an LLM: objects (id, label, position, size, on, near), room bounds
  GET  /a/<id>                         2D control surface (top-down floor plan, click = point there)
"""
from __future__ import annotations
import hmac, json, os, re, struct, threading, time
from collections import deque
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
SID = r"([a-z0-9]{10})"
SYN = {"couch": "sofa", "tv": "television", "fridge": "refrigerator", "telly": "television", "coffee maker": "coffee machine",
       "espresso machine": "coffee machine", "bin": "trash can", "rubbish bin": "trash can", "garbage can": "trash can",
       "table": "coffee table", "carpet": "rug", "flower": "plant", "houseplant": "plant", "mug": "cup", "screen": "monitor",
       "computer": "laptop", "washer": "washing machine", "bath": "bathtub", "speakers": "speaker", "lamp": "lamp"}
S: dict = {}          # filled by install(): DATA, points_bin, read_status
_scene_cache: dict = {}
TOKEN = os.environ.get("SPACECLOUD_AGENT_TOKEN", "")          # set it to require a token for writes (cloud: per-space tokens)


# ---------------------------------------------------------------- per-space agent state
class Agent:
    def __init__(self):
        self.cond = threading.Condition()
        self.seq = 0
        self.events: deque = deque(maxlen=64)
        self.state = {"visible": False, "xyz": None, "object": None, "say": "", "mood": "happy"}

    def push(self, ev: dict) -> dict:
        with self.cond:
            self.seq += 1
            ev = {**ev, "seq": self.seq, "t": round(time.time(), 3)}
            self.events.append(ev)
            if ev["action"] == "hide": self.state.update(visible=False, say="", object=None)
            else:
                self.state["visible"] = True
                if ev["action"] == "point":
                    for k in ("xyz", "object", "box", "normal", "near"): self.state[k] = ev.get(k)
                if "say" in ev: self.state["say"] = ev["say"]
                if ev.get("mood"): self.state["mood"] = ev["mood"]
            self.state["seq"] = self.seq
            self.cond.notify_all()
            return ev

    def after(self, seq: int, wait: float) -> list:
        with self.cond:
            if self.seq <= seq and wait > 0: self.cond.wait(timeout=wait)
            return [e for e in self.events if e["seq"] > seq]


class MemoryStore:
    """Per-space agent state. The only place state lives: a cloud version swaps this for Redis (list + pub/sub) or a DB
    with the same three calls (push / after / state), so several server instances can share one space."""
    def __init__(self):
        self._spaces: dict = {}; self._lock = threading.Lock()
    def get(self, sid) -> Agent:
        with self._lock: return self._spaces.setdefault(sid, Agent())


STORE = MemoryStore()
def agent(sid) -> Agent: return STORE.get(sid)


def authorize(h, sid: str, write: bool) -> bool:
    """Single access check for every agent route. Local: open, or a shared token for writes when SPACECLOUD_AGENT_TOKEN
    is set. Cloud later: look up the space's owner/share settings and the caller's token here (reads too)."""
    if not S["read_status"](sid):
        h.js({"error": "no such space"}, 404); return False
    if write and TOKEN:
        got = (h.headers.get("Authorization") or "").removeprefix("Bearer ").strip() or h.headers.get("X-Agent-Token") or ""
        if not hmac.compare_digest(got, TOKEN):
            h.js({"error": "agent token required"}, 401); return False
    return True


# ---------------------------------------------------------------- scene understanding
def _objects(scan: Path) -> list:
    """Objects with stable ids. Prefers segments.json (segmentation lane) when it has positions, else detections.json."""
    raw = []
    for name in ("segments.json", "detections.json"):
        f = scan / name
        if not f.exists(): continue
        try: d = json.loads(f.read_text())
        except Exception: continue
        items = d.get("objects") or d.get("segments") or [] if isinstance(d, dict) else d
        items = [o for o in items if isinstance(o, dict) and o.get("center") and o.get("size") and o.get("label")]
        if items: raw = items; break
    counts: dict = {}
    out = []
    for i, o in sorted(enumerate(raw), key=lambda t: (-float(t[1].get("score", 0)), -int(t[1].get("views", 0)), t[0])):
        label = str(o["label"]).strip().lower()
        counts[label] = counts.get(label, 0) + 1
        oid = str(o.get("id") or f"{re.sub(r'[^a-z0-9]+', '-', label).strip('-')}-{counts[label]}")
        out.append({"id": oid, "label": label, "center": [round(float(v), 3) for v in o["center"]],
                    "size": [round(float(v), 3) for v in o["size"]], "score": round(float(o.get("score", 1)), 2),
                    "views": int(o.get("views", 0)), "index": i})
    return out


def scene(sid) -> dict | None:
    scan = S["DATA"] / sid / "scan"
    if not scan.exists(): return None
    stamp = tuple((f.name, f.stat().st_mtime) for f in (scan / "segments.json", scan / "detections.json") if f.exists())
    hit = _scene_cache.get(sid)
    if hit and hit[0] == stamp: return hit[1]
    raw = S["points_bin"](scan)
    n = struct.unpack_from("<I", raw, 0)[0]
    p = np.frombuffer(raw, dtype=np.dtype([("p", "<f4", 3), ("c", "u1", 4)]), count=n, offset=4)["p"].astype(np.float32)
    lo = np.percentile(p, 1, axis=0) if n else np.array([-2, -1.3, -2]); hi = np.percentile(p, 99, axis=0) if n else np.array([2, 1.2, 2])
    floor = float(np.percentile(p[:, 1], 1.5)) if n else -1.3
    ceil = float(np.percentile(p[:, 1], 99.5)) if n else floor + 2.5
    # surface heightmap (top of furniture, ignoring the ceiling) for "click on the floor plan" targets
    cell = 0.12
    nx, nz = max(1, int((hi[0] - lo[0]) / cell) + 1), max(1, int((hi[2] - lo[2]) / cell) + 1)
    hm = np.full((nx, nz), -np.inf, np.float32)
    q = p[(p[:, 1] < floor + min(1.9, (ceil - floor) * 0.78))]
    ix = np.clip(((q[:, 0] - lo[0]) / cell).astype(int), 0, nx - 1); iz = np.clip(((q[:, 2] - lo[2]) / cell).astype(int), 0, nz - 1)
    np.maximum.at(hm, (ix, iz), q[:, 1])
    objs = _objects(scan)
    for o in objs:   # what stands on what, and what's near what
        c, s = np.array(o["center"]), np.array(o["size"])
        bottom = c[1] - s[1] / 2
        o["height_above_floor"] = round(float(bottom - floor), 2)
        best = None
        for b in objs:
            if b is o: continue
            bc, bs = np.array(b["center"]), np.array(b["size"])
            top = bc[1] + bs[1] / 2
            inside = abs(c[0] - bc[0]) < bs[0] / 2 + 0.05 and abs(c[2] - bc[2]) < bs[2] / 2 + 0.05
            if inside and -0.12 < bottom - top < 0.15 and bs[0] * bs[2] > s[0] * s[2] and (best is None or top > best[1]): best = (b["id"], top)
        if best: o["on"] = best[0]
        if o["height_above_floor"] < 0.12: o.setdefault("on", "floor")
    for o in objs:
        c = np.array(o["center"])
        d = sorted(((float(np.linalg.norm((np.array(b["center"]) - c)[[0, 2]])), b["id"]) for b in objs if b is not o))
        o["near"] = [i for dist, i in d[:3] if dist < 1.5]
    sc = {"space": sid, "units": "meters", "up": "+y", "floor_y": round(floor, 3), "ceiling_y": round(ceil, 3),
          "bounds": {"min": [round(float(v), 2) for v in lo], "max": [round(float(v), 2) for v in hi]},
          "objects": objs, "_hm": (hm, float(lo[0]), float(lo[2]), cell)}
    _scene_cache[sid] = (stamp, sc)
    return sc


def public_scene(sc: dict) -> dict:
    out = {k: v for k, v in sc.items() if not k.startswith("_")}
    out["objects"] = [{k: v for k, v in o.items() if k not in ("index",)} for o in sc["objects"]]
    out["how_to_point"] = ('POST /api/spaces/<id>/agent {"action":"point","target":{"object":"<id or label>"},"say":"short line"}; '
                           'targets can also be {"xyz":[x,y,z]} or {"grid":{"x":0..1,"y":0..1,"layer":0..6}} (top-down plan, layer 0 = surface, 1..6 = floor..ceiling)')
    return out


def find_object(sc: dict, q) -> dict | None:
    objs = sc["objects"]
    if isinstance(q, int): return next((o for o in objs if o["index"] == q), None)
    q = str(q).strip().lower()
    if not q: return None
    for o in objs:
        if o["id"] == q: return o
    m = re.match(r"^(.*?)[\s#-]*(\d+)$", q)          # "chair 2" -> second chair
    base, nth = (m.group(1), int(m.group(2))) if m and m.group(1) else (q, 1)
    for cand in (base, SYN.get(base, base), base.rstrip("s")):
        same = [o for o in objs if o["label"] == cand]
        if same: return same[min(nth, len(same)) - 1]
    part = [o for o in objs if base in o["label"] or o["label"] in base]
    return part[0] if part else None


def resolve(sc: dict, target) -> dict:
    """target -> {"xyz": tip position, "normal": surface up, "object": {...}?}"""
    if isinstance(target, str): target = {"object": target}
    if not isinstance(target, dict): raise ValueError("target must be an object")
    if "object" in target or "label" in target:
        o = find_object(sc, target.get("object", target.get("label")))
        if not o: raise LookupError(f"no object like {target.get('object', target.get('label'))!r}; see /agent/scene")
        c, s = o["center"], o["size"]
        return {"xyz": [c[0], round(c[1] + s[1] / 2, 3), c[2]], "normal": [0, 1, 0],
                "object": {"id": o["id"], "label": o["label"], "index": o["index"]}, "box": {"center": c, "size": s}}
    if "xyz" in target:
        x, y, z = (float(v) for v in target["xyz"])
        return {"xyz": [round(x, 3), round(y, 3), round(z, 3)], "normal": [0, 1, 0]}
    if "grid" in target:
        g = target["grid"]; lo, hi = sc["bounds"]["min"], sc["bounds"]["max"]
        x = lo[0] + float(g.get("x", 0.5)) * (hi[0] - lo[0]); z = lo[2] + float(g.get("y", 0.5)) * (hi[2] - lo[2])
        layer = int(g.get("layer", 0) or 0)
        if 1 <= layer <= 6:
            y = sc["floor_y"] + (layer - 0.5) / 6 * (sc["ceiling_y"] - sc["floor_y"])
        else:
            hm, x0, z0, cell = sc["_hm"]
            i = int(np.clip((x - x0) / cell, 0, hm.shape[0] - 1)); j = int(np.clip((z - z0) / cell, 0, hm.shape[1] - 1))
            win = hm[max(0, i - 1):i + 2, max(0, j - 1):j + 2]
            y = float(np.max(win)) if np.isfinite(win).any() else sc["floor_y"]
        near = min(sc["objects"], key=lambda o: (o["center"][0] - x) ** 2 + (o["center"][2] - z) ** 2, default=None)
        out = {"xyz": [round(x, 3), round(y, 3), round(z, 3)], "normal": [0, 1, 0]}
        if near and (near["center"][0] - x) ** 2 + (near["center"][2] - z) ** 2 < 0.25 ** 2 and layer == 0:
            out["near"] = near["id"]
        return out
    raise ValueError("target needs object, xyz or grid")


def _eta(ev: dict) -> float:
    glide = 1.4 if ev["action"] == "point" else 0.0
    say = ev.get("say") or ""
    return round(glide + (0.9 + 0.055 * len(say) if say else 0.4) + float(ev.get("hold") or 0), 2)


def do_action(sid: str, a: dict) -> dict:
    act = a.get("action") or ("point" if "target" in a else "say" if "say" in a else None)
    if act not in ("point", "say", "hide"): raise ValueError("action must be point, say or hide")
    ev: dict = {"action": act}
    if a.get("say") is not None: ev["say"] = str(a["say"])[:280]
    if a.get("mood"): ev["mood"] = str(a["mood"])[:16]
    if a.get("bot"): ev["bot"] = str(a["bot"])[:24]
    if a.get("hold"): ev["hold"] = max(0.0, min(30.0, float(a["hold"])))
    if act == "point":
        sc = scene(sid)
        if sc is None: raise LookupError("space has no scan")
        ev.update(resolve(sc, a.get("target")))
    ev = agent(sid).push(ev)
    return {"seq": ev["seq"], "eta": _eta(ev), "resolved": {k: ev[k] for k in ("xyz", "object", "near") if k in ev}}


# ---------------------------------------------------------------- routes
def post_agent(h, m):
    sid = m.group(1)
    if not authorize(h, sid, write=True): return
    n = int(h.headers.get("Content-Length") or 0)
    if n > 64_000: return h.js({"error": "too large"}, 413)
    try: body = json.loads(h.rfile.read(n) or b"{}")
    except Exception: return h.js({"error": "body must be JSON"}, 400)
    try:
        if isinstance(body, list): return h.js({"results": [do_action(sid, a) for a in body[:20]]})
        return h.js(do_action(sid, body))
    except LookupError as e: return h.js({"error": str(e)}, 404)
    except (ValueError, TypeError) as e: return h.js({"error": str(e)}, 400)


def get_state(h, m):
    sid = m.group(1)
    if authorize(h, sid, write=False): h.js(agent(sid).state | {"seq": agent(sid).seq})


def get_scene(h, m):
    sid = m.group(1)
    if not authorize(h, sid, write=False): return
    sc = scene(sid)
    h.js(public_scene(sc) if sc else {"error": "no scan yet"}, 200 if sc else 404)


def get_events(h, m):
    sid = m.group(1)
    if not authorize(h, sid, write=False): return
    qs = dict(kv.split("=", 1) for kv in (h.path.split("?", 1)[1].split("&") if "?" in h.path else []) if "=" in kv)
    try: after, wait = int(qs.get("after", 0)), min(30.0, float(qs.get("wait", 25)))
    except ValueError: return h.js({"error": "bad query"}, 400)
    a = agent(sid)
    h.js({"events": a.after(after, wait), "seq": a.seq})


def get_stream(h, m):
    sid = m.group(1)
    if not authorize(h, sid, write=False): return
    a = agent(sid)
    h.send_response(200)
    for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache, no-transform"), ("Access-Control-Allow-Origin", "*"), ("X-Accel-Buffering", "no")):
        h.send_header(k, v)
    h.end_headers()
    try:
        st = dict(a.state); st["action"] = "state"; st["seq"] = a.seq
        h.wfile.write(f"retry: 1500\nevent: agent\ndata: {json.dumps(st)}\n\n".encode()); h.wfile.flush()
        seq = a.seq
        try:   # reconnect after a proxy/network drop: replay what was missed (still in the ring buffer)
            last = int(h.headers.get("Last-Event-ID") or -1)
            if 0 <= last < seq: seq = last
        except ValueError: pass
        while True:
            evs = a.after(seq, 15)
            if not evs:
                h.wfile.write(b": ping\n\n"); h.wfile.flush(); continue
            for e in evs:
                h.wfile.write(f"id: {e['seq']}\nevent: agent\ndata: {json.dumps(e)}\n\n".encode())
                seq = e["seq"]
            h.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    h.close_connection = True


def get_js(h, m):
    f = HERE / "agent.js"
    h.send(200, f.read_bytes(), "text/javascript; charset=utf-8", {"Cache-Control": "no-cache"})


def get_pad(h, m):
    sid = m.group(1)
    if not authorize(h, sid, write=False): return
    html = (HERE / "agent_pad.html").read_text().replace("__SID__", sid)
    h.send(200, html.encode(), "text/html; charset=utf-8")


def install(g: dict):
    """Called from server.py with its globals(): registers routes on EXTRA_GET / EXTRA_POST."""
    S.update(DATA=g["DATA"], points_bin=g["points_bin"], read_status=g["read_status"])
    g["EXTRA_GET"].extend([
        (rf"^/api/spaces/{SID}/agent$", get_state),
        (rf"^/api/spaces/{SID}/agent/scene$", get_scene),
        (rf"^/api/spaces/{SID}/agent/stream$", get_stream),
        (rf"^/api/spaces/{SID}/agent/events$", get_events),
        (r"^/agent\.js$", get_js),
        (rf"^/a/{SID}$", get_pad),
    ])
    g["EXTRA_POST"].append((rf"^/api/spaces/{SID}/agent$", post_agent))
