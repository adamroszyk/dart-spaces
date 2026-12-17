# dart spaces

Host your own 3D spaces. Scan a room with your phone, open it in any browser as a 3D model with its objects labelled,
save notes, pictures, links and 3D models into it in layers, let friends join with a link and ask questions in the room,
and let your AI agent answer them, give tours with the Dart cursor and edit the room through MCP.

Everything runs on your own computer (Mac, Linux, a NAS, a small server). No account, no cloud, your scans stay with you.

```
phone scan (.spacehd / .ply)  ──►  dart-spaces serve  ──►  http://localhost:8765/s/<id>   (3D viewer)
                                        │   ▲                     ▲
                                 MCP ◄──┘   └── public https link ┘  (friends: look around, ask questions)
```

---

## For AI agents: install it for your user

Follow these steps in order. Each one ends with a check. Stop and tell the user if a check fails twice.

**1. Install** (needs Python 3.10+; [uv](https://docs.astral.sh/uv/) is the easiest way and brings its own Python):

```sh
uv tool install git+https://github.com/adamroszyk/dart-spaces      # or: pipx install git+https://github.com/adamroszyk/dart-spaces
dart-spaces --help                                            # check: prints the command list
```

No uv or pipx? `python3 -m pip install --user git+https://github.com/adamroszyk/dart-spaces`. In a clone of this repo: `uv tool install .`.

**2. Start the server** and keep it running (pick one):

```sh
dart-spaces serve                          # foreground; data in ~/dart-spaces, port 8765
```
- macOS, in the background, also after a restart: `scripts/install-launchd.sh` (from a clone), or tell the user to keep a terminal open.
- Linux: `scripts/install-systemd.sh` (user service), or `nohup dart-spaces serve > ~/dart-spaces.log 2>&1 &`.
- Docker: in a clone: `docker build -t dart-spaces . && docker run -d --name dart-spaces -p 8765:8765 -v ~/dart-spaces:/data dart-spaces`, then `docker exec dart-spaces dart-spaces token` for the owner token.

Check: `curl -s http://localhost:8765/healthz` prints `{"ok": true, ...}`.

**3. Check the whole install:**

```sh
dart-spaces doctor          # every line "ok" (cloudflared is optional)
dart-spaces demo            # makes the demo room; prints its link
```
Open the printed link in the user's browser: a small living room with a sofa, a table, a plant, a lamp and a rug.
From a clone, `python tests/smoke_test.py` runs the full end-to-end check (server, layers, questions, permissions, every MCP tool) and prints `ALL PASS`.

**4. Connect the MCP server** so you can work with the spaces:

```sh
claude mcp add dart-spaces -- dart-spaces mcp                        # Claude Code
```
Claude Desktop / other MCP clients (`claude_desktop_config.json` or the client's equivalent):
```json
{ "mcpServers": { "dart-spaces": { "command": "dart-spaces", "args": ["mcp"] } } }
```
If the client can't find `dart-spaces`, use the full path from `which dart-spaces`.
The MCP server talks to the running server at `DART_URL` (default `http://localhost:8765`); on another machine, set `DART_URL` and `DART_TOKEN` (from `dart-spaces token`) in its `env`.
Check: the client lists 14 dart-spaces tools; `list_spaces` returns the demo room.

**5. Tell the user** how to add their own room (next section) and how to share it (`share_link`).

---

## Make a space

| From | How |
|---|---|
| **Phone, Dart app** (iPhone with LiDAR) | Export the space (`.spacehd`), then upload it on the phone at the `/new` page. |
| **Phone, any scanner app** (Polycam, Scaniverse, 3D Scanner App, Record3D, ...) | Export a **.ply** (point cloud or mesh) and upload it at `/new`. Tick "Z-up" if it comes in lying on its side. |
| **Computer** | `dart-spaces import room.spacehd` or `dart-spaces import scan.ply [--up z]`, or the agent's `create_space` tool. |
| **Demo** | `dart-spaces demo` |

**The `/new` page on the phone:** `dart-spaces serve` prints a line like `phone http://192.168.1.20:8765/new?t=…`.
Open it once on the phone (same Wi-Fi; the `?t=` part makes that phone an owner, it is remembered), then upload from the Files app.
From a video, with no app at all, is next on the roadmap (see below).

---

## Share a space

```sh
dart-spaces share          # -> https://something.trycloudflare.com   (needs cloudflared: brew install cloudflared)
```
or the agent's `share_link` tool. Send `<that address>/s/<id>` to friends. The link lasts while the server runs; for a
fixed address put the server behind your own domain (Cloudflare Tunnel, Tailscale Funnel, Caddy, ...) and set
`DART_PUBLIC_URL=https://your.domain` so links use it.

What visitors can do: look around, switch points / mesh / photo view, leave notes and **questions** in the room.
Only the owner can change things: anyone with the owner token (`dart-spaces token`; send it as
`Authorization: Bearer <token>`, or open any page once with `?t=<token>`). Without a public address, requests from this
computer count as the owner too. Once a public address is active (`share` or `DART_PUBLIC_URL`), only the token counts,
because a reverse proxy on this computer can make visitors look local. The CLI and MCP send the token by themselves;
in your own browser open `http://localhost:8765/?t=<token>` once. Keep the token private: it is in `DART_DATA/.token`. Spaces are link-only; list one on the home
page with `update_space(listed=true)`.

---

## What an agent can do (MCP tools)

| Tool | What it does |
|---|---|
| `list_spaces`, `describe_space` | See the spaces; objects with ids, labels, positions and sizes (metres, +Y up), layers, notes and questions |
| `create_space`, `update_space`, `edit_object` | Import a scan or the demo; rename, list/unlist; fix object labels or remove wrong ones |
| `add_layer`, `save_to_room`, `change_item`, `set_layer` | Save notes, labels, images, links, 3D models (.glb) and highlight boxes into the room, in named layers everyone sees live |
| `list_questions`, `answer_question`, `leave_note` | Answer what visitors asked; the Dart cursor flies to the spot and says the answer |
| `point_at` | Fly the Dart cursor to an object or point and say something: tours, "it's over here" |
| `share_link` | Public https link for others to join |

Example prompts: *"Give my living room a 'Renovation ideas' layer: paint the back wall sage green, swap the rug, and
show where a 2 m bookshelf would fit."* · *"Answer the open questions in my spaces."* · *"Make a public link to the kitchen."*

---

## HTTP API

Everything the viewer and the MCP use is plain HTTP + JSON; the full route list is at the top of
[`dart_spaces/server.py`](dart_spaces/server.py). The agent cursor (`/api/spaces/<id>/agent`) is documented in
[`dart_spaces/vendor/agent_api.py`](dart_spaces/vendor/agent_api.py).

## Settings

| Env | Default | |
|---|---|---|
| `DART_DATA` | `~/dart-spaces` | where spaces live (one folder each) |
| `DART_PORT` / `DART_HOST` | `8765` / `0.0.0.0` | listen address (`127.0.0.1` = this computer only) |
| `DART_TOKEN` | generated in `DART_DATA/.token` | owner token |
| `DART_PUBLIC_URL` | | your own https address for links |
| `DART_URL` | `http://localhost:8765` | where the CLI / MCP find the server |

## Formats

Spaces use the Dart scan layout, in the phone's ARKit frame (metres, +Y up, gravity aligned): `points.bin` (u32 count +
xyz f32 + RGBA8), `mesh.bin` (u32 vertices, u32 indices, pos+normal f32, u32 indices), `photos.json` + `photos/`
(intrinsics + camera-to-world, for the textured view), `objects.json` (labelled 3D boxes). A `.spacehd` is a stored zip
of that folder.

## Roadmap

- **Space from a phone video, no app:** record a walkaround on the `/new` page; the server reconstructs it
  (MapAnything, Apache-2.0 weights; COLMAP as a CPU fallback). Research: `docs/phone-capture.md`.
- More imports: Polycam raw data, Record3D `.r3d`, nerfstudio / COLMAP folders, GLB / OBJ.
- Object detection on the server for scans without labels (optional, needs PyTorch).

## Troubleshooting

- `can't reach the server`: start it (`dart-spaces serve`) or set `DART_URL`.
- `owner only` (403): you're coming through the public link or another machine: use the token (`dart-spaces token`).
- Port in use: `dart-spaces serve --port 8780` and `DART_URL=http://localhost:8780`.
- The room is lying on its side: re-import with `--up z`.
- `share` fails: install `cloudflared`, or the network blocks Cloudflare; use your own domain with `DART_PUBLIC_URL`.

## License

MIT, see [LICENSE](LICENSE).
