"""MCP server for dart-spaces: lets an AI agent read a 3D space, save things into it, add layers, answer the
questions visitors leave, move the Dart cursor, and hand out a public link.

Talks to a running `dart-spaces serve` over HTTP (DART_URL, default http://localhost:8765) with the owner token
(DART_TOKEN, else the token file in DART_DATA). Positions are metres in the room's frame, +Y up (floor is usually y = 0).
"""
from __future__ import annotations
import json, mimetypes, os, urllib.error, urllib.request
from pathlib import Path
try:                                   # mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:                    # mcp 1.x
    from mcp.server.fastmcp import FastMCP

BASE = os.environ.get("DART_URL", "http://localhost:8765").rstrip("/")
mcp = FastMCP("dart-spaces", instructions=(
    "Host and edit 3D spaces (scanned rooms). Start with list_spaces, then describe_space to see the objects and their positions. "
    "Things you save land in layers that every viewer sees live. Visitors leave questions in a room: list_questions, then "
    "answer_question (the Dart cursor flies there and says the answer). share_link gives a public https link."))


def _token():
    t = os.environ.get("DART_TOKEN")
    if t: return t
    f = Path(os.environ.get("DART_DATA", Path.home() / "dart-spaces")) / ".token"
    return f.read_text().strip() if f.exists() else ""


def _call(method, path, body=None, data=None, headers=None, timeout=60):
    h = {"Authorization": f"Bearer {_token()}"}
    h.update(headers or {})
    if body is not None: data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try: msg = json.loads(e.read()).get("error")
        except Exception: msg = str(e)
        raise RuntimeError(f"{e.code}: {msg}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"dart-spaces server not reachable at {BASE} ({e.reason}). Start it: dart-spaces serve")


def _wait(sid, secs=900):
    import time
    t0 = time.time()
    while True:
        s = _call("GET", f"/api/spaces/{sid}")
        if s["state"] in ("done", "failed") or time.time() - t0 > secs: return s
        time.sleep(0.5)


def _anchor(object_name, xyz):
    a = {}
    if object_name: a["object"] = object_name
    if xyz: a["xyz"] = [float(v) for v in xyz]
    return a


# ------------------------------------------------------------------ read
@mcp.tool()
def list_spaces() -> list[dict]:
    """All spaces on this server: id, name, state, number of objects, visibility and viewer link."""
    return [{k: s.get(k) for k in ("id", "name", "state", "objects", "visibility", "url", "message")} for s in _call("GET", "/api/spaces")]


@mcp.tool()
def describe_space(space: str) -> dict:
    """What is in a space: room bounds, objects (id, label, centre and size in metres, what they stand on / are near),
    its layers with their items, and the notes and questions visitors left. Use the object ids/labels and positions
    when saving things or answering."""
    st = _call("GET", f"/api/spaces/{space}")
    try: scene = _call("GET", f"/api/spaces/{space}/agent/scene")
    except RuntimeError: scene = None
    if not scene:
        scene = {"objects": _call("GET", f"/api/spaces/{space}/detections.json").get("objects", [])}
    return {"space": {k: st.get(k) for k in ("id", "name", "state", "url", "visibility")}, "scene": scene,
            "layers": _call("GET", f"/api/spaces/{space}/layers")["layers"],
            "comments": _call("GET", f"/api/spaces/{space}/comments")["items"]}


# ------------------------------------------------------------------ create / change spaces
@mcp.tool()
def create_space(file_path: str = "", name: str = "", z_up: bool = False, demo: bool = False) -> dict:
    """Make a new space from a scan file on this machine: a .spacehd (Dart app export) or a .ply point cloud / mesh
    (Polycam, Scaniverse, 3D Scanner App, ...). z_up=True for Z-up exports (Blender and many scanners).
    demo=True makes the built-in demo living room instead. Returns the space with its viewer link."""
    if demo:
        r = _call("POST", "/api/spaces/demo", {"name": name or "Demo living room"})
    else:
        f = Path(file_path).expanduser()
        if not f.is_file(): raise RuntimeError(f"no such file: {f}")
        from .formats import sniff
        sniff(f.open("rb").read(8), f.name)
        r = _call("POST", "/api/spaces", data=f.read_bytes(), timeout=3600, headers={
            "Content-Type": "application/octet-stream", "X-Space-Name": name or f.stem, "X-Name": f.name, "X-Up": "z" if z_up else "y"})
    return _wait(r["id"])


@mcp.tool()
def update_space(space: str, name: str = "", listed: bool | None = None) -> dict:
    """Rename a space, or list it on the server's home page (listed=True) / keep it link-only (listed=False)."""
    b = {}
    if name: b["name"] = name
    if listed is not None: b["visibility"] = "listed" if listed else "unlisted"
    return _call("POST", f"/api/spaces/{space}", b)


@mcp.tool()
def edit_object(space: str, object_id: str, new_label: str = "", delete: bool = False) -> dict:
    """Fix the room's object list: rename a detected object (e.g. 'table' -> 'dining table') or remove a wrong one."""
    return _call("POST", f"/api/spaces/{space}/objects/{object_id}", {"delete": True} if delete else {"label": new_label})


# ------------------------------------------------------------------ layers: save things into the room
@mcp.tool()
def add_layer(space: str, name: str, description: str = "", visible: bool = True) -> dict:
    """Create a layer: a named, toggleable set of things in the room (e.g. 'Renovation ideas', 'Shopping list',
    'Tour stops'). Returns the layer with its id for save_to_room."""
    return _call("POST", f"/api/spaces/{space}/layers", {"name": name, "description": description, "visible": visible})


@mcp.tool()
def save_to_room(space: str, kind: str, text: str = "", url: str = "", file_path: str = "", object_name: str = "",
                 xyz: list[float] | None = None, layer: str = "saved", size: list[float] | None = None,
                 color: str = "", scale: float | None = None) -> dict:
    """Save something into the room, live for everyone viewing it.
    kind: note (text card) | label (short tag) | image (url or file_path) | link (url, gets a preview card) |
          model (3D .glb/.gltf from url or file_path, placed at the anchor, scale in metres-per-unit) | box (highlight
          volume: xyz = centre, size = [w,h,d] m, color).
    Anchor: object_name (id or label from describe_space; sits on top of it) or xyz [x,y,z] in metres (+Y up).
    layer: a layer id from add_layer; 'saved' (default) is created on first use."""
    b = {"kind": kind, **_anchor(object_name, xyz)}
    if text: b["text"] = text
    if url: b["url"] = url
    if size: b["size"] = [float(v) for v in size]
    if color: b["color"] = color
    if scale is not None: b["scale"] = float(scale)
    if file_path:
        f = Path(file_path).expanduser()
        if not f.is_file(): raise RuntimeError(f"no such file: {f}")
        a = _call("POST", f"/api/spaces/{space}/assets", data=f.read_bytes(), timeout=600,
                  headers={"Content-Type": mimetypes.guess_type(f.name)[0] or "application/octet-stream", "X-Name": f.name})
        b["asset"] = a["asset"]
    return _call("POST", f"/api/spaces/{space}/layers/{layer}/items", b)


@mcp.tool()
def change_item(space: str, layer: str, item_id: str, text: str = "", url: str = "", object_name: str = "",
                xyz: list[float] | None = None, size: list[float] | None = None, color: str = "", delete: bool = False) -> dict:
    """Change or move something saved in the room (new text, url, anchor, size, colour), or delete it."""
    if delete: return _call("POST", f"/api/spaces/{space}/layers/{layer}/items/{item_id}/delete")
    b = _anchor(object_name, xyz)
    if text: b["text"] = text
    if url: b["url"] = url
    if size: b["size"] = [float(v) for v in size]
    if color: b["color"] = color
    return _call("POST", f"/api/spaces/{space}/layers/{layer}/items/{item_id}", b)


@mcp.tool()
def set_layer(space: str, layer: str, visible: bool | None = None, name: str = "", description: str = "", delete: bool = False) -> dict:
    """Show/hide, rename, describe or delete a layer."""
    if delete: return _call("POST", f"/api/spaces/{space}/layers/{layer}/delete")
    b = {}
    if visible is not None: b["visible"] = visible
    if name: b["name"] = name
    if description: b["description"] = description
    return _call("POST", f"/api/spaces/{space}/layers/{layer}", b)


# ------------------------------------------------------------------ questions from visitors
@mcp.tool()
def list_questions(space: str = "", unanswered_only: bool = True) -> list[dict]:
    """Questions visitors left in rooms (all spaces, or one). Each has the space, id, text, author and where in the room
    it was asked (object or xyz). Answer them with answer_question."""
    items = _call("GET", "/api/questions" + ("?open=1" if unanswered_only else ""))["items"]
    return [q for q in items if not space or q["space"] == space]


@mcp.tool()
def answer_question(space: str, question_id: str, answer: str, say_it: bool = True) -> dict:
    """Answer a visitor's question. The answer is stored under the question, and with say_it the Dart cursor flies to
    where it was asked and says it, live in every open viewer."""
    return _call("POST", f"/api/spaces/{space}/comments/{question_id}/answer", {"text": answer, "by": "agent", "say": say_it})


@mcp.tool()
def leave_note(space: str, text: str, object_name: str = "", xyz: list[float] | None = None) -> dict:
    """Leave a note pinned in the room (shown in the viewer's notes)."""
    return _call("POST", f"/api/spaces/{space}/comments", {"text": text, "kind": "note", "author": "agent", **_anchor(object_name, xyz)})


# ------------------------------------------------------------------ the Dart cursor
@mcp.tool()
def point_at(space: str, object_name: str = "", xyz: list[float] | None = None, say: str = "",
             mood: str = "happy", bot: str = "guide") -> dict:
    """Fly the Dart cursor to an object (id or label) or a point and optionally say something, live for every viewer.
    mood: happy | curious | wow | thinking. Use it to give tours or show where things are."""
    tgt = {"object": object_name} if object_name else {"xyz": [float(v) for v in xyz]} if xyz else None
    a = {"action": "point", "target": tgt, "mood": mood, "bot": bot} if tgt else {"action": "say", "bot": bot}
    if say: a["say"] = say
    return _call("POST", f"/api/spaces/{space}/agent", a)


# ------------------------------------------------------------------ sharing
@mcp.tool()
def share_link(space: str = "") -> dict:
    """A public https link others can open to join a space (starts a Cloudflare quick tunnel on first use; needs
    cloudflared installed, or DART_PUBLIC_URL set on the server). Visitors can look around and leave questions; only
    the owner (and this agent) can change things."""
    url = _call("POST", "/api/share", {}, timeout=60)["public_url"]
    return {"public_url": url, "space_url": f"{url}/s/{space}" if space else None}


def main():
    mcp.run()


if __name__ == "__main__":
    main()
