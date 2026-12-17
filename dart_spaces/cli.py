"""dart-spaces command line.

  dart-spaces serve [--port 8765] [--data ~/dart-spaces] [--host 0.0.0.0]   run the server (viewer at http://localhost:8765)
  dart-spaces demo                                                         add the demo room (checks an install without a scan)
  dart-spaces import <file> [--name N] [--up y|z]                          add a .spacehd (Dart app) or .ply scan
  dart-spaces list                                                         spaces and their links
  dart-spaces share                                                        public https link (Cloudflare quick tunnel)
  dart-spaces token                                                        the owner token (phones, agents on other machines)
  dart-spaces doctor                                                       check the install, print what is missing
  dart-spaces mcp                                                          MCP server on stdio (for Claude and other agents)
Server address for the client commands: --url or DART_URL (default http://localhost:8765).
"""
from __future__ import annotations
import argparse, json, os, shutil, sys, urllib.request, urllib.error
from pathlib import Path


def _url(a): return (getattr(a, "url", None) or os.environ.get("DART_URL") or "http://localhost:8765").rstrip("/")


def _token():
    t = os.environ.get("DART_TOKEN")
    if t: return t
    f = Path(os.environ.get("DART_DATA", Path.home() / "dart-spaces")) / ".token"
    return f.read_text().strip() if f.exists() else ""


def call(base, method, path, body=None, data=None, headers=None, timeout=120):
    h = {"Authorization": f"Bearer {_token()}"} if _token() else {}
    h.update(headers or {})
    if body is not None: data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try: msg = json.loads(e.read()).get("error")
        except Exception: msg = str(e)
        raise SystemExit(f"error {e.code}: {msg}")
    except urllib.error.URLError as e:
        raise SystemExit(f"can't reach the server at {base} ({e.reason}). Start it with: dart-spaces serve")


def wait_done(base, sid, secs=600):
    import time
    t0 = time.time()
    while time.time() - t0 < secs:
        s = call(base, "GET", f"/api/spaces/{sid}")
        if s["state"] in ("done", "failed"): return s
        time.sleep(0.5)
    return s


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dart-spaces", description="Host your own 3D spaces (room scans).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--port", type=int); s.add_argument("--host"); s.add_argument("--data"); s.add_argument("--quiet", action="store_true")
    for name in ("demo", "list", "share", "doctor"):
        p = sub.add_parser(name); p.add_argument("--url")
    i = sub.add_parser("import"); i.add_argument("file"); i.add_argument("--name"); i.add_argument("--up", choices=["y", "z"], default="y"); i.add_argument("--url")
    sub.add_parser("token"); sub.add_parser("mcp")
    a = ap.parse_args(argv)

    if a.cmd == "serve":
        from .server import serve
        return serve(a.port, a.host, a.data, a.quiet)
    if a.cmd == "mcp":
        from .mcp_server import main as mcp_main
        return mcp_main()
    if a.cmd == "token":
        from . import server
        print(server.token()); return
    base = _url(a)
    if a.cmd == "doctor": return doctor(base)
    if a.cmd == "demo":
        r = call(base, "POST", "/api/spaces/demo", {}); r = wait_done(base, r["id"])
        print(f"{r['state']}: {r['url']}"); return
    if a.cmd == "import":
        f = Path(a.file).expanduser()
        if not f.is_file(): raise SystemExit(f"no such file: {f}")
        from .formats import sniff
        try: sniff(f.open("rb").read(8), f.name)
        except ValueError as e: raise SystemExit(str(e))
        r = call(base, "POST", "/api/spaces", data=f.read_bytes(), timeout=3600,
                 headers={"Content-Type": "application/octet-stream", "X-Space-Name": a.name or f.stem, "X-Name": f.name, "X-Up": a.up})
        r = wait_done(base, r["id"])
        print(f"{r['state']}: {r['url']}" + (f"  ({r.get('message')})" if r["state"] != "done" else "")); return
    if a.cmd == "list":
        for x in call(base, "GET", "/api/spaces"): print(f"{x['id']}  {x['state']:<10} {x.get('name',''):<28} {x['url']}")
        return
    if a.cmd == "share":
        print(call(base, "POST", "/api/share", {}, timeout=60)["public_url"]); return


def doctor(base):
    ok = True
    def line(good, text, fix=""):
        nonlocal ok; ok &= good
        print(("  ok   " if good else "  MISSING ") + text + (f"\n         fix: {fix}" if fix and not good else ""))
    print("dart-spaces doctor")
    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]} (3.10+)", "install Python 3.10 or newer (or use uv: https://docs.astral.sh/uv/)")
    try: import numpy; line(True, f"numpy {numpy.__version__}")
    except ImportError: line(False, "numpy", "pip install numpy")
    try: import mcp; line(True, "mcp (agent tools)")
    except ImportError: line(False, "mcp (agent tools)", "pip install 'mcp>=1.2'")
    vendor = Path(__file__).parent / "vendor"
    line((vendor / "viewer.html").exists() and (vendor / "agent.js").exists(), "viewer files", "reinstall the package (vendor/ is missing)")
    cf = shutil.which("cloudflared")
    print(("  ok   " if cf else "  optional ") + "cloudflared (public links)" + ("" if cf else "\n         install: brew install cloudflared  |  https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"))
    try:
        with urllib.request.urlopen(base + "/healthz", timeout=3) as r: h = json.loads(r.read())
        line(True, f"server at {base}: {h['spaces']} spaces" + (f", public {h['public_url']}" if h.get("public_url") else ""))
    except Exception:
        line(False, f"server at {base}", "dart-spaces serve   (keep it running; see README 'Run it in the background')")
    print("all good" if ok else "fix the MISSING lines above")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
