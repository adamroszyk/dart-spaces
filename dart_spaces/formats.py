"""Scan formats: import a .spacehd / .ply / demo room into a space folder, and make what the viewer reads.

A space folder (DATA/<id>/):
  status.json        {id, name, state, progress, message, created, objects}
  scan/              the scan in the Dart layout: points.bin, mesh.bin, photos.json + photos/, objects.json, detections.json, meta.json
  layers.json        layers of things saved into the room (server.py)
  comments.json      notes + questions left by visitors, with answers
  assets/            files saved into the room (images, 3D models)
World frame everywhere: metres, +Y up, gravity aligned (the ARKit frame of the phone that scanned it).
"""
from __future__ import annotations
import json, re, shutil, struct, zipfile
from pathlib import Path
import numpy as np

PT = np.dtype([("p", "<f4", 3), ("c", "u1", 4)])     # points.bin record: xyz float32 + RGBA8


def sniff(head: bytes, name: str = "") -> str:
    n = name.lower()
    if head[:4] == b"PK\x03\x04": return "spacehd"
    if head[:3] == b"ply": return "ply"
    if n.endswith(".spacehd") or n.endswith(".zip"): return "spacehd"
    if n.endswith(".ply"): return "ply"
    raise ValueError("unknown format: send a .spacehd (Dart app) or a .ply point cloud / mesh")


# ---------------------------------------------------------------- .spacehd (stored zip of the phone's scan folder)
def unpack_spacehd(pkg: Path, dst: Path):
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg) as z:
        names = [i.filename for i in z.infolist() if not i.is_dir()]
        # some packages wrap everything in one top folder: strip it
        tops = {n.split("/")[0] for n in names}
        strip = len(tops) == 1 and all("/" in n for n in names)
        for info in z.infolist():
            if info.is_dir(): continue
            name = info.filename.split("/", 1)[1] if strip else info.filename
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts or any(p.startswith(".") for p in parts) or len(parts) > 3: continue
            out = dst / name
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as f: shutil.copyfileobj(src, f)
    if not any((dst / f).exists() for f in ("meta.json", "points.bin", "mesh.bin")):
        raise ValueError("not a Dart / Space HD scan (no meta.json, points.bin or mesh.bin inside)")


# ---------------------------------------------------------------- .ply (Polycam, Scaniverse, 3D Scanner App, Record3D, Open3D, ...)
_PLY_T = {"char": "i1", "uchar": "u1", "int8": "i1", "uint8": "u1", "short": "<i2", "ushort": "<u2", "int16": "<i2", "uint16": "<u2",
          "int": "<i4", "uint": "<u4", "int32": "<i4", "uint32": "<u4", "float": "<f4", "float32": "<f4", "double": "<f8", "float64": "<f8"}


def read_ply(path: Path):
    """-> (xyz float32 [n,3], rgb uint8 [n,3] | None, faces int [m,3] | None). Binary little-endian or ASCII."""
    raw = path.read_bytes()
    end = raw.find(b"end_header")
    if not raw.startswith(b"ply") or end < 0: raise ValueError("not a PLY file")
    body = raw.index(b"\n", end) + 1
    header = raw[:body].decode("ascii", "replace").splitlines()
    fmt = next((l.split()[1] for l in header if l.startswith("format")), "ascii")
    if fmt == "binary_big_endian": raise ValueError("big-endian PLY is not supported: re-export as binary little-endian")
    elems, cur = [], None
    for l in header:
        w = l.split()
        if not w: continue
        if w[0] == "element": cur = {"name": w[1], "n": int(w[2]), "props": []}; elems.append(cur)
        elif w[0] == "property" and cur is not None:
            if w[1] == "list": cur["props"].append((w[4], "list", _PLY_T[w[2]], _PLY_T[w[3]]))
            else: cur["props"].append((w[2], _PLY_T[w[1]]))
    xyz = rgb = faces = None
    if fmt == "ascii":
        toks = raw[body:].split(); i = 0
        for e in elems:
            if e["name"] == "vertex" and all(len(p) == 2 for p in e["props"]):
                k = len(e["props"]); a = np.array(toks[i:i + k * e["n"]], dtype=np.float64).reshape(e["n"], k); i += k * e["n"]
                names = [p[0] for p in e["props"]]
                xyz = a[:, [names.index(c) for c in "xyz"]].astype(np.float32)
                if all(c in names for c in ("red", "green", "blue")): rgb = a[:, [names.index(c) for c in ("red", "green", "blue")]].astype(np.uint8)
            elif e["name"] == "face":
                fl = []
                for _ in range(e["n"]):
                    c = int(toks[i]); idx = [int(t) for t in toks[i + 1:i + 1 + c]]; i += 1 + c
                    fl += [[idx[0], idx[j], idx[j + 1]] for j in range(1, c - 1)]
                faces = np.array(fl, dtype=np.int64) if fl else None
            else:
                i += e["n"] * len(e["props"])
        return xyz, rgb, faces
    off = body
    for e in elems:
        if all(len(p) == 2 for p in e["props"]):
            dt = np.dtype([(p[0], p[1]) for p in e["props"]])
            a = np.frombuffer(raw, dtype=dt, count=e["n"], offset=off); off += dt.itemsize * e["n"]
            if e["name"] == "vertex":
                xyz = np.stack([a["x"], a["y"], a["z"]], 1).astype(np.float32)
                cols = [c for c in ("red", "green", "blue") if c in a.dtype.names] or [c for c in ("r", "g", "b") if c in a.dtype.names]
                if len(cols) == 3:
                    c = np.stack([a[k] for k in cols], 1)
                    rgb = (c * 255 if c.dtype.kind == "f" else c).clip(0, 255).astype(np.uint8)
        elif e["name"] == "face" and len(e["props"]) == 1 and e["props"][0][1] == "list":
            _, _, ct, it = e["props"][0]; cs, isz = np.dtype(ct).itemsize, np.dtype(it).itemsize
            first = int(np.frombuffer(raw, dtype=ct, count=1, offset=off)[0])
            rec = np.dtype([("c", ct), ("i", it, first)])
            a = np.frombuffer(raw, dtype=rec, count=e["n"], offset=off)
            if np.all(a["c"] == first):     # all faces the same size (the usual case): vectorised
                off += rec.itemsize * e["n"]; idx = a["i"].astype(np.int64)
                faces = np.concatenate([idx[:, [0, j, j + 1]] for j in range(1, first - 1)]) if first >= 3 else None
            else:                            # mixed polygons: walk them
                fl = []
                for _ in range(e["n"]):
                    c = int(np.frombuffer(raw, dtype=ct, count=1, offset=off)[0]); off += cs
                    idx = np.frombuffer(raw, dtype=it, count=c, offset=off).astype(np.int64); off += isz * c
                    fl += [[idx[0], idx[j], idx[j + 1]] for j in range(1, c - 1)]
                faces = np.array(fl, dtype=np.int64) if fl else None
        else:
            raise ValueError(f"PLY element '{e['name']}' with list properties is not supported")
    if xyz is None: raise ValueError("PLY has no vertices")
    return xyz, rgb, faces


def import_ply(path: Path, scan: Path, up: str = "y"):
    xyz, rgb, faces = read_ply(path)
    if up == "z": xyz = np.stack([xyz[:, 0], xyz[:, 2], -xyz[:, 1]], 1)   # Z-up exports (Blender, many scanners) -> Y-up
    scan.mkdir(parents=True, exist_ok=True)
    if rgb is None: rgb = np.full((len(xyz), 3), 200, np.uint8)
    write_points(scan / "points.bin", xyz, rgb)
    if faces is not None and len(faces): write_mesh(scan / "mesh.bin", xyz, faces)
    lo, hi = xyz.min(0), xyz.max(0)
    (scan / "meta.json").write_text(json.dumps({"source": "ply", "file": path.name, "points": int(len(xyz)), "faces": int(len(faces)) if faces is not None else 0,
                                                "bounds": [lo.tolist(), hi.tolist()]}))


# ---------------------------------------------------------------- writers (Dart scan layout)
def write_points(f: Path, xyz, rgb):
    rec = np.zeros(len(xyz), PT); rec["p"] = xyz; rec["c"][:, :3] = rgb; rec["c"][:, 3] = 255
    f.write_bytes(struct.pack("<I", len(rec)) + rec.tobytes())


def write_mesh(f: Path, v, faces):
    v = v.astype(np.float32); faces = faces.astype(np.uint32)
    n = np.zeros_like(v)
    tri = v[faces]; fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    for k in range(3): np.add.at(n, faces[:, k], fn)
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
    vert = np.concatenate([v, n.astype(np.float32)], 1)
    f.write_bytes(struct.pack("<II", len(v), faces.size) + vert.tobytes() + faces.tobytes())


def points_bin(scan: Path, cap=350_000) -> bytes:
    """Downsampled cloud for the viewer: u32 n + n x (3 f32 + RGBA8). From points.bin, else the mesh vertices."""
    p = scan / "points.bin"
    if p.exists():
        raw = p.read_bytes(); n = struct.unpack_from("<I", raw, 0)[0]
        rec = np.frombuffer(raw, dtype=PT, count=n, offset=4)
    elif (scan / "mesh.bin").exists():
        raw = (scan / "mesh.bin").read_bytes(); nv = struct.unpack_from("<I", raw, 0)[0]
        v = np.frombuffer(raw, dtype="<f4", count=nv * 6, offset=8).reshape(nv, 6)[:, :3]
        rec = np.zeros(nv, PT); rec["p"] = v; rec["c"] = (200, 255, 60, 255)
    else:
        rec = np.zeros(0, PT)
    if len(rec) > cap: rec = rec[np.random.default_rng(1).choice(len(rec), cap, replace=False)]
    return struct.pack("<I", len(rec)) + rec.tobytes()


def objects_to_detections(scan: Path) -> int:
    """The phone's objects.json (dart/CONTRACT.md) -> detections.json for the viewer, unless a detector already wrote one."""
    det, obj = scan / "detections.json", scan / "objects.json"
    if det.exists():
        try:
            d = json.loads(det.read_text()); return len(d.get("objects", d) if isinstance(d, dict) else d)
        except Exception: return 0
    if not obj.exists(): det.write_text(json.dumps({"objects": []})); return 0
    o = json.loads(obj.read_text())
    out = []
    for x in o.get("objects", []):
        s = x.get("size") or [0.3, 0.3, 0.3]
        yaw = float(x.get("yaw") or 0)
        c, si = abs(np.cos(yaw)), abs(np.sin(yaw))      # axis-aligned box around the oriented one (viewer boxes are axis-aligned)
        out.append({"id": x.get("id"), "label": x.get("label", "object"), "score": x.get("confidence"), "center": x.get("center"),
                    "size": [s[0] * c + s[2] * si, s[1], s[0] * si + s[2] * c], "category": x.get("category"), "src": x.get("source")})
    det.write_text(json.dumps({"objects": out, "source": "objects.json"}))
    return len(out)


# ---------------------------------------------------------------- demo room (so an install can be checked without a scan)
def make_demo(scan: Path):
    rng = np.random.default_rng(7)
    W, D, H = 4.4, 3.6, 2.5
    pts, cols = [], []

    def plane(n, f, col, jitter=0.015):
        u = rng.random((n, 2)); p = f(u); pts.append(p + rng.normal(0, 0.002, p.shape))
        cols.append(np.clip(np.array(col) + rng.normal(0, jitter * 255, (n, 3)), 0, 255))
    plane(60000, lambda u: np.stack([(u[:, 0] - .5) * W, 0 * u[:, 0], (u[:, 1] - .5) * D], 1), (150, 118, 86))           # oak floor
    plane(30000, lambda u: np.stack([(u[:, 0] - .5) * W, u[:, 1] * H, -D / 2 + 0 * u[:, 0]], 1), (226, 221, 210))         # back wall
    plane(24000, lambda u: np.stack([-W / 2 + 0 * u[:, 0], u[:, 1] * H, (u[:, 0] - .5) * D], 1), (214, 208, 198))         # left wall
    plane(24000, lambda u: np.stack([W / 2 + 0 * u[:, 0], u[:, 1] * H, (u[:, 0] - .5) * D], 1), (214, 208, 198))          # right wall
    objs = [("sofa", "seating", (-.6, .42, -1.25), (2.1, .84, .92), (92, 104, 128)),
            ("coffee table", "table", (-.6, .22, -.1), (1.1, .44, .6), (120, 84, 52)),
            ("plant", "plant", (1.7, .6, -1.4), (.5, 1.2, .5), (70, 130, 64)),
            ("lamp", "lighting", (.75, .8, -1.45), (.35, 1.6, .35), (236, 222, 180)),
            ("rug", "decor", (-.6, .01, -.3), (2.4, .02, 1.7), (178, 74, 78))]
    for _, _, c, s, col in objs:      # solid boxes: points on each face
        c, s = np.array(c), np.array(s)
        n = int(4000 + 9000 * (s[0] * s[2] + s[1] * (s[0] + s[2])))
        q = rng.random((n, 3)) - .5; ax = rng.integers(0, 3, n); q[np.arange(n), ax] = np.sign(q[np.arange(n), ax]) * .5
        pts.append(c + q * s); cols.append(np.clip(np.array(col) * (0.8 + 0.4 * (q[:, 1:2] + .5)) + rng.normal(0, 6, (n, 3)), 0, 255))
    xyz = np.concatenate(pts).astype(np.float32); rgb = np.concatenate(cols).astype(np.uint8)
    scan.mkdir(parents=True, exist_ok=True)
    write_points(scan / "points.bin", xyz, rgb)
    (scan / "objects.json").write_text(json.dumps({"version": 1, "source": ["demo"], "yaw": 0,
        "room": {"width": W, "depth": D, "height": H, "floorY": 0, "center": [0, 0, 0]},
        "objects": [{"id": i + 1, "label": l, "category": k, "center": list(c), "size": list(s), "yaw": 0, "confidence": 1.0, "source": "demo"}
                    for i, (l, k, c, s, _) in enumerate(objs)]}))
    (scan / "meta.json").write_text(json.dumps({"source": "demo", "points": int(len(xyz))}))


def safe_name(s: str, n=80) -> str:
    return re.sub(r"[\x00-\x1f]", "", str(s or "space")).strip()[:n] or "space"
