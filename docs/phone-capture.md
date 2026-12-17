# dart-spaces: creating a space from a phone without an app (research, 2026-12-16)

Timings marked "est." are unbenchmarked estimates.

## 1. Capturing in the browser

**iOS Safari (26 and 27): no AR capture.** No WebXR on iPhone (caniuse; WebKit bug 309550). Safari 27 adds `<model>` on iOS and visionOS-only WebXR fixes, nothing for iPhone AR. **The web cannot reach LiDAR or ARKit poses.** What a page can still do:
- `getUserMedia` + `MediaRecorder` video. iOS 26 bugs: corrupted MP4s, rotation regressions (one fixed in Safari 27), capture stops in background tabs.
- `DeviceMotionEvent.requestPermission()` (user tap) gives per-frame gravity for alignment.
- **Simpler and more robust:** `<input type="file" accept="video/*" capture>`. Native Camera app quality (4K HEVC), no MediaRecorder bugs, but no IMU log.

**Chrome on Android (ARCore phones):** WebXR `immersive-ar` with hit-test, Depth Sensing (CPU/GPU depth from ARCore, raw or smoothed since about Chrome 139) and Raw Camera Access (shipped 2022) together give **posed RGB plus coarse depth from a web page**. This is real web capture, but Android only.

**PWA:** same APIs and backgrounding limits as Safari; a UX wrapper, not a new capability.

## 2. App Clips: the "no download" path to LiDAR quality

Apple's App Clip docs (current page, checked through sosumi):
- **Frameworks:** an App Clip has the same frameworks as the full app, except the ones listed as returning no data. ARKit is **not** on that list, so `ARWorldTrackingConfiguration.sceneReconstruction = .mesh`, sceneDepth and posed frames should work. Core Motion returns no data, but ARKit's gravity alignment is internal to ARKit, so that does not matter.
- **No background work:** no background `URLSession`. The upload has to finish while the clip is on screen, so show a progress screen.
- **Size limits:** 10 MB (iOS 15 and earlier), 15 MB (iOS 16), **25 MB on iOS 27.3+**. The limit is **100 MB uncompressed** for iOS 17+ when the clip uses digital invocation only (website, Safari banner, Messages, Maps, Spotlight) and has no iOS 16 support. The App Store Connect *demo link* also allows 100 MB together with QR, NFC and App Clip Codes. A Swift capture plus upload clip fits easily under 15 MB.
- **Invocation:** Smart App Banner, Messages link, QR, NFC, App Clip Code. Ships inside the full app (Dart), which must contain the same feature.
- **Self-hosting problem:** the clip is registered to *our* domain. Pass the target server in the invocation URL (`https://<our-domain>/clip?server=https://their.host`) and upload there with a one-time token. Verify with advanced App Clip experiences. LiDAR is Pro-only; non-LiDAR iPhones still give ARKit-posed frames.

## 3. Reconstructing on the server from a plain video or photos

Plan for a 1-minute video: sample about 2 fps (100–150 frames) at a long side of 518 px.

| Option | License (red flag = NC) | Metric scale | Apple Silicon / CPU | 1-min room, est. |
|---|---|---|---|---|
| **MapAnything** (Meta, `facebook/map-anything-apache`) | **Apache-2.0** repo and Apache checkpoint. The default checkpoint is CC BY-NC | **Yes** (metric points, poses, intrinsics) | PyTorch; falls back to CPU in code; MPS untested | GPU about 1 min; M-series about 5–15 min est.; CPU slow |
| **Depth Anything 3** | Repo Apache-2.0. **Only DA3-SMALL, DA3-BASE and DA3-Metric are Apache.** LARGE, GIANT and NESTED (the metric multi-view model) are **CC BY-NC** | Nested is metric (NC); with BASE you get scale from Metric-Large | MPS works (community: BASE about 93 ms per image) | M-series a few min est. Exports glb, ply, npz and COLMAP-format extrinsics |
| **VGGT** | Code is commercial-OK. Only **VGGT-1B-Commercial** (gated form, no military use) is usable; the original 1B is NC | No (up to scale) | Community `vggt-mps` port | A40 about 2 s per 24 views; Mac minutes |
| **π³ / Pi3X** | Code BSD-3. **Weights CC BY-NC: red flag** | Pi3X gives approximate metric | PyTorch | — |
| **MASt3R / MASt3R-SfM, DUSt3R, CUT3R** | **CC BY-NC-SA: red flag** | MASt3R has a metric head | slow on CPU | — |
| **Fast3R** | **FAIR Noncommercial: red flag** | No | CUDA | — |
| **COLMAP 4 (global mapper = GLOMAP, merged in 4.0) + OpenMVS** | COLMAP BSD; **OpenMVS AGPL-3.0** (fine for an open-source server, copyleft) | No (needs a reference) | Pure CPU, Homebrew | 20–60 min CPU est.; fails on white walls |
| **Apple Object Capture** (`PhotogrammetrySession`, macOS) | Apple API (Mac only) | Only with depth/LiDAR samples | Apple Silicon native | Built for objects; Area mode is the closest fit; rooms are not a supported case and forums report failures |
| **Gaussian splats (optional layer)** | **Brush Apache-2.0** (Metal/wgpu, runs on Mac); gsplat Apache-2.0 (CUDA); **OpenSplat AGPL-3.0** (CPU/MPS) | inherits from poses | Brush on M-series | 10–30 min est. |

**Conversion:** OpenCV w2c → invert → flip camera Y/Z = ARKit c2w; gravity from IMU or floor-plane RANSAC (+Y up); TSDF-fuse depth (Open3D, MIT) → `mesh.bin`, voxel-downsample → `points.bin`, keyframes → `photos.json`. Existing texturing works unchanged.

## 4. Existing apps and formats to import from

- **Polycam:** with Developer Mode on, "Raw data" exports (LiDAR or Room mode) include images, ARKit/optimised poses and depth. The format is documented in Polycam's open-source **polyform** (MIT), which has a nerfstudio converter. Standard exports are GLB (free tier) and PLY/OBJ (paid tiers).
- **Record3D** (LGPL-2.1 viewer libs): `.r3d` is a zip of RGB, LiDAR depth and a metadata JSON with per-frame poses and intrinsics. nerfstudio supports it (`ns-process-data record3d`). Also exports PLY sequences, OBJ, glTF and RGBD mp4. Note one issue: front-camera poses come out as zeros.
- **3D Scanner App** (Laan Labs): Share → "All Data" gives per-frame JPG + JSON with ARKit pose and intrinsics, plus depth and confidence. Verify the layout on a sample.
- **Scaniverse:** PLY, SPZ (splat), GLB, FBX, USDZ. No camera poses, so it only imports as mesh or point cloud.
- Interop targets worth reading: **nerfstudio `transforms.json`** (the common format for posed images) and the **COLMAP** text model.

## 5. Recommendation

**v1 primary (works on any phone, no install):** a page on the self-hosted server that does two things:
1. Records a 60 s walkaround. Use `<input capture>` for robustness, plus an optional in-page recorder that also logs DeviceMotion gravity.
2. Uploads it with resumable chunks (tus).

On the server, run **MapAnything-Apache** (metric, Apache) → TSDF mesh + points + posed keyframes → the existing viewer. CPU and MPS are the default and CUDA is optional. Keep model weights behind one `models/` adapter so DA3-BASE or VGGT-Commercial can be swapped in.

**Fallback:**
- **COLMAP 4 global mapper + OpenMVS** (pure CPU, mature, no ML weights). Recover scale from a door-height or A4-sheet prompt.
- For LiDAR-quality scans on Pro iPhones: an **App Clip** in the existing Dart app, invoked by a Smart App Banner or QR code, that uploads `.spacehd` directly. This is the best "no download" result, but it depends on App Store review.

**Day-one import formats:**
1. `.spacehd` (native).
2. A plain video (mp4/mov) or a zip of photos.
3. **nerfstudio `transforms.json`** + images (covers Polycam raw via polyform, Record3D via nerfstudio, and most research tools).
4. **COLMAP** sparse model + images.
5. **Record3D `.r3d`** and **Polycam raw** zip (native parsers: they carry LiDAR depth).
6. **PLY / GLB / OBJ** mesh or point cloud, imported without photos (covers Scaniverse and 3D Scanner App).

Later: 3D Scanner App "All Data", SPZ splats.

## Sources
- WebKit bug, WebXR on iOS: https://bugs.webkit.org/show_bug.cgi?id=309550 · caniuse WebXR: https://caniuse.com/webxr
- Safari 27 release notes: https://developer.apple.com/documentation/safari-release-notes/safari-27-release-notes · WWDC26 WebKit: https://webkit.org/blog/17967/
- MediaRecorder iOS 26 bugs: https://bugs.webkit.org/show_bug.cgi?id=300990 , https://developer.apple.com/forums/thread/797987
- Chrome WebXR raw camera: https://groups.google.com/a/chromium.org/g/blink-dev/c/LoCH4tthbsI · depth: https://groups.google.com/a/chromium.org/g/blink-dev/c/6z48GgKC95I · https://www.w3.org/TR/2026/WD-webxr-depth-sensing-1-20260825/
- App Clip functionality and size: https://developer.apple.com/documentation/appclip/choosing-the-right-functionality-for-your-app-clip · WWDC23 10178: https://developer.apple.com/videos/play/wwdc2023/10178/
- MapAnything: https://github.com/facebookresearch/map-anything · https://huggingface.co/facebook/map-anything-apache · https://arxiv.org/abs/2509.13414
- Depth Anything 3: https://github.com/ByteDance-Seed/Depth-Anything-3 · MPS numbers: https://pypi.org/project/awesome-depth-anything-3/
- VGGT: https://github.com/facebookresearch/vggt · https://huggingface.co/facebook/VGGT-1B-Commercial · MPS port: https://github.com/jmanhype/vggt-mps
- Pi3: https://github.com/yyfz/Pi3 · MASt3R: https://github.com/naver/mast3r · DUSt3R: https://github.com/naver/dust3r · CUT3R: https://github.com/CUT3R/CUT3R · Fast3R: https://github.com/facebookresearch/fast3r
- COLMAP 4 / GLOMAP: https://colmap.github.io/changelog.html · https://github.com/colmap/glomap · OpenMVS: https://github.com/cdcseacave/openMVS
- Brush: https://github.com/ArthurBrussee/brush · gsplat: https://github.com/nerfstudio-project/gsplat · OpenSplat: https://github.com/pierotofy/OpenSplat
- Object Capture: https://developer.apple.com/documentation/realitykit/photogrammetrysession · https://developer.apple.com/videos/play/wwdc2024/10107/
- Polycam export: https://learn.poly.cam/hc/en-us/articles/27756102599572 · polyform: https://github.com/PolyCam/polyform · Record3D: https://github.com/marek-simonik/record3d
