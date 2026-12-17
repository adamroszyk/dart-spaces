"""End-to-end check of an install: server, demo room, layers, visitor questions, owner-only writes, and every MCP tool.

  python tests/smoke_test.py          (uses a temporary data folder and a free port; prints PASS / FAIL lines)
"""
import asyncio, json, os, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
fails = 0


def check(ok, what):
    global fails
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    fails += 0 if ok else 1


def req(base, method, path, body=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    r = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=30) as x: return x.status, json.loads(x.read() or b"null")
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"null")


async def mcp_checks(env, sid):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable, args=["-m", "dart_spaces.cli", "mcp"], env=env)
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = {t.name for t in (await s.list_tools()).tools}
        want = {"list_spaces", "describe_space", "create_space", "update_space", "edit_object", "add_layer", "save_to_room",
                "change_item", "set_layer", "list_questions", "answer_question", "leave_note", "point_at", "share_link"}
        check(want <= tools, f"MCP lists {len(tools)} tools" + ("" if want <= tools else f" (missing {want - tools})"))

        async def call(tool, **a):
            res = await s.call_tool(tool, a)
            txt = "".join(c.text for c in res.content if hasattr(c, "text"))
            if getattr(res, "is_error", getattr(res, "isError", False)): raise RuntimeError(f"{tool}: {txt}")
            try: return json.loads(txt)
            except json.JSONDecodeError: return txt
        spaces = await call("list_spaces")
        check(any(x["id"] == sid for x in (spaces if isinstance(spaces, list) else [spaces])), "MCP list_spaces sees the demo room")
        d = await call("describe_space", space=sid)
        labels = [o.get("label") for o in d["scene"]["objects"]]
        check("sofa" in labels, f"MCP describe_space: {len(labels)} objects ({', '.join(labels[:5])})")
        lay = await call("add_layer", space=sid, name="Renovation ideas", description="what we'd change")
        it = await call("save_to_room", space=sid, kind="note", text="Paint this wall sage green", xyz=[0, 1.5, -1.75], layer=lay["id"])
        await call("save_to_room", space=sid, kind="label", text="new rug here", object_name="rug")
        await call("save_to_room", space=sid, kind="box", xyz=[1.7, 0.6, -1.4], size=[0.6, 1.2, 0.6], color="#ff459e", layer=lay["id"])
        ch = await call("change_item", space=sid, layer=lay["id"], item_id=it["id"], text="Paint this wall sage green (Farrow & Ball No. 300)")
        check("Farrow" in ch["text"], "MCP add_layer + save_to_room (note, label, box) + change_item")
        await call("set_layer", space=sid, layer=lay["id"], visible=True)
        qs = await call("list_questions", space=sid)
        qs = qs if isinstance(qs, list) else [qs]
        check(len(qs) == 1 and qs[0]["text"].startswith("How big"), f"MCP list_questions finds the visitor's question ({len(qs)})")
        a = await call("answer_question", space=sid, question_id=qs[0]["id"], answer="About 2.1 m wide and 0.9 m deep.")
        check(a.get("answer", {}).get("text", "").startswith("About"), "MCP answer_question stores the answer")
        p = await call("point_at", space=sid, object_name="plant", say="This plant needs light", mood="curious")
        check(p.get("resolved") is not None or "seq" in p, "MCP point_at moves the cursor")
        await call("leave_note", space=sid, text="Agent was here", object_name="lamp")
        o = await call("edit_object", space=sid, object_id="lamp", new_label="floor lamp")
        check(o.get("label") == "floor lamp", "MCP edit_object renames an object")
        u = await call("update_space", space=sid, name="Demo room (edited)", listed=True)
        check(u.get("visibility") == "listed", "MCP update_space renames and lists the space")
        left = await call("list_questions", space=sid)
        check(not left or left == "[]", "no open questions after answering")


def public_mode_checks():
    """With a public address set (a reverse proxy on this machine may forward visitors without proxy headers),
    a request from this machine without the token must not count as the owner."""
    data = tempfile.mkdtemp(prefix="dart-smoke-pub-")
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    base = f"http://localhost:{port}"
    env = {**os.environ, "DART_DATA": data, "DART_PUBLIC_URL": "https://example.invalid", "DART_QUIET": "1", "PYTHONPATH": str(ROOT)}
    srv = subprocess.Popen([sys.executable, "-m", "dart_spaces.cli", "serve", "--port", str(port), "--data", data, "--quiet"], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try: urllib.request.urlopen(base + "/healthz", timeout=1); break
            except Exception: time.sleep(0.2)
        code, _ = req(base, "POST", "/api/spaces/demo", {})
        check(code == 403, "public mode: no token from this machine is not the owner (403)")
        tok = (Path(data) / ".token").read_text().strip()
        code, s = req(base, "POST", "/api/spaces/demo", {}, {"Authorization": f"Bearer {tok}"})
        check(code == 201 and s["url"].startswith("https://example.invalid/s/"), "public mode: the token works and links use the public address")
    finally:
        srv.terminate()


def main():
    data = tempfile.mkdtemp(prefix="dart-smoke-")
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    base = f"http://localhost:{port}"
    env = {**os.environ, "DART_DATA": data, "DART_URL": base, "DART_QUIET": "1", "PYTHONPATH": str(ROOT)}
    srv = subprocess.Popen([sys.executable, "-m", "dart_spaces.cli", "serve", "--port", str(port), "--data", data, "--quiet"], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(50):
            try: urllib.request.urlopen(base + "/healthz", timeout=1); break
            except Exception: time.sleep(0.2)
        check(True, f"server up on {base}")
        code, s = req(base, "POST", "/api/spaces/demo", {})
        sid = s["id"]
        for _ in range(100):
            code, s = req(base, "GET", f"/api/spaces/{sid}")
            if s["state"] in ("done", "failed"): break
            time.sleep(0.2)
        check(s["state"] == "done" and s.get("objects") == 5, f"demo room: {s['state']}, {s.get('objects')} objects")
        html = urllib.request.urlopen(f"{base}/s/{sid}").read().decode()
        check("/dart/layers.js" in html and sid in html, "viewer page serves with layers")
        check(len(urllib.request.urlopen(f"{base}/api/spaces/{sid}/points.bin").read()) > 100_000, "points.bin")
        # a visitor through the public link (proxied): may ask, may not change anything
        vis = {"X-Forwarded-For": "203.0.113.9"}
        code, c = req(base, "POST", f"/api/spaces/{sid}/comments", {"text": "How big is the sofa?", "object": "sofa"}, vis)
        check(code == 201 and c["kind"] == "question", "visitor can leave a question")
        code, _ = req(base, "POST", f"/api/spaces/{sid}/layers", {"name": "hack"}, vis)
        check(code == 403, "visitor can't add layers (403)")
        code, _ = req(base, "POST", f"/api/spaces/{sid}/delete", {}, vis)
        check(code == 403, "visitor can't delete the space (403)")
        tok = (Path(data) / ".token").read_text().strip()
        code, _ = req(base, "POST", f"/api/spaces/{sid}/layers", {"name": "with token"}, {**vis, "Authorization": f"Bearer {tok}"})
        check(code == 201, "the owner token works from anywhere")
        asyncio.run(mcp_checks(env, sid))
        tokh = {"Authorization": f"Bearer {tok}"}
        req(base, "POST", f"/api/spaces/{sid}", {"name": "</script><script>alert(1)</script>"}, tokh)
        home = urllib.request.urlopen(base + "/").read().decode()
        check("<script>alert(1)" not in home, "a space name can't inject script into the home page")
        public_mode_checks()
        code, L = req(base, "GET", f"/api/spaces/{sid}/layers")
        n = sum(len(l["items"]) for l in L["layers"])
        check(n == 3, f"layers saved: {len(L['layers'])} layers, {n} items")
    finally:
        srv.terminate()
        err = srv.stderr.read().decode().strip()
        if err: print("server stderr:\n" + err[-2000:])
    print("ALL PASS" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
