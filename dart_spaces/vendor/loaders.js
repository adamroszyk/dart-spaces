// Space Cloud web-set loaders (CONTRACT.md "Formats"). ES module, no dependencies except the meshopt decoder for mesh.mo.
//
//   import { loadPointsQ9, loadMeshMO, loadLabels } from "./loaders.js";
//   const pts = await loadPointsQ9(url, { onPreview: p => drawFirst(p) });   // {positions, colors, count, preview, bmin, bmax}
//   const mesh = await loadMeshMO(url);    // {positions, normals, colors, indices, vertexCount, indexCount, bmin, bmax}
//   const lab = await loadLabels(url);     // Uint16Array (point_labels.bin / mesh_labels.bin), 0 = no object
//
// colors are sRGB bytes (rgb, 3 per point / vertex); the viewer converts to linear itself.
// parsePointsQ9(arrayBuffer) / parseMeshMO(arrayBuffer) do the same on bytes you already have (tests, workers).

export const MESHOPT_DECODER_URL = "https://unpkg.com/meshoptimizer@0.22.0/meshopt_decoder.module.js";

// ---------------------------------------------------------------- points.q9
// magic "SPQ9" | u32 count | u32 preview | f32 bmin[3] | f32 bmax[3]  (36 B)  then count x (u16 x,y,z quantized, u8 r,g,b)
const Q9_HEADER = 36, Q9_STRIDE = 9;

function q9Header(buf) {
  const dv = new DataView(buf.buffer ?? buf, buf.byteOffset ?? 0);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== "SPQ9") throw new Error(`points.q9: bad magic ${JSON.stringify(magic)}`);
  const f = o => dv.getFloat32(o, true);
  return { count: dv.getUint32(4, true), preview: dv.getUint32(8, true),
           bmin: [f(12), f(16), f(20)], bmax: [f(24), f(28), f(32)] };
}

// decode points [from, to) of the record bytes (Uint8Array starting at the header) into positions/colors
function q9Decode(bytes, h, from, to, positions, colors) {
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const s = [0, 1, 2].map(k => (h.bmax[k] - h.bmin[k]) / 65535);
  for (let i = from; i < to; i++) {
    const o = Q9_HEADER + i * Q9_STRIDE;
    positions[i * 3] = h.bmin[0] + dv.getUint16(o, true) * s[0];
    positions[i * 3 + 1] = h.bmin[1] + dv.getUint16(o + 2, true) * s[1];
    positions[i * 3 + 2] = h.bmin[2] + dv.getUint16(o + 4, true) * s[2];
    colors[i * 3] = bytes[o + 6]; colors[i * 3 + 1] = bytes[o + 7]; colors[i * 3 + 2] = bytes[o + 8];
  }
}

export function parsePointsQ9(buffer) {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const h = q9Header(bytes);
  if (bytes.byteLength < Q9_HEADER + h.count * Q9_STRIDE) throw new Error("points.q9: truncated");
  const positions = new Float32Array(h.count * 3), colors = new Uint8Array(h.count * 3);
  q9Decode(bytes, h, 0, h.count, positions, colors);
  return { positions, colors, count: h.count, preview: h.preview, bmin: h.bmin, bmax: h.bmax };
}

/** Streams points.q9; calls opts.onPreview({positions, colors, count: preview, ...}) as soon as the preview prefix is in. */
export async function loadPointsQ9(url, opts = {}) {
  const r = await (opts.fetch ?? fetch)(url);
  if (!r.ok) throw new Error(`points.q9: HTTP ${r.status}`);
  if (!r.body || !opts.onPreview) return parsePointsQ9(await r.arrayBuffer());
  const reader = r.body.getReader();
  let head = new Uint8Array(0), buf = null, n = 0, h = null, positions, colors, previewSent = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (value && value.byteLength) {
      if (!buf) {                                   // still collecting the 36-byte header
        const t = new Uint8Array(head.byteLength + value.byteLength); t.set(head); t.set(value, head.byteLength); head = t;
        if (head.byteLength >= Q9_HEADER) {
          h = q9Header(head);
          buf = new Uint8Array(Math.max(Q9_HEADER + h.count * Q9_STRIDE, head.byteLength)); buf.set(head); n = head.byteLength;
          positions = new Float32Array(h.count * 3); colors = new Uint8Array(h.count * 3);
        }
      } else {
        if (n + value.byteLength > buf.byteLength) { const t = new Uint8Array(n + value.byteLength); t.set(buf.subarray(0, n)); buf = t; }
        buf.set(value, n); n += value.byteLength;
      }
    }
    if (h && !previewSent && n >= Q9_HEADER + h.preview * Q9_STRIDE) {
      q9Decode(buf, h, 0, h.preview, positions, colors);
      previewSent = true;
      opts.onPreview({ positions: positions.subarray(0, h.preview * 3), colors: colors.subarray(0, h.preview * 3),
                       count: h.preview, total: h.count, bmin: h.bmin, bmax: h.bmax });
    }
    if (done) break;
  }
  const bytes = buf ? buf.subarray(0, n) : head;
  if (!h || bytes.byteLength < Q9_HEADER + h.count * Q9_STRIDE) throw new Error("points.q9: truncated");
  q9Decode(bytes, h, previewSent ? h.preview : 0, h.count, positions, colors);
  return { positions, colors, count: h.count, preview: h.preview, bmin: h.bmin, bmax: h.bmax };
}

// ---------------------------------------------------------------- mesh.mo
// u32 jsonLen | JSON {format:"meshopt"|"gzip", vertexCount, indexCount, vertexSize:16, vertexBytes, indexBytes, bmin, bmax, attrs}
// | vertex stream (vertexBytes) | index stream (indexBytes). Vertex (16 B): u16 x,y,z,pad | i8 nx,ny,nz,pad | u8 r,g,b,255.
let decoderPromise = null;
async function meshoptDecoder(url) {
  if (!decoderPromise) decoderPromise = import(/* @vite-ignore */ url).then(async m => { await m.MeshoptDecoder.ready; return m.MeshoptDecoder; });
  return decoderPromise;
}

async function gunzip(bytes) {
  const s = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return new Uint8Array(await new Response(s).arrayBuffer());
}

export async function parseMeshMO(buffer, opts = {}) {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const jl = dv.getUint32(0, true);
  const hdr = JSON.parse(new TextDecoder().decode(bytes.subarray(4, 4 + jl)));
  const vsrc = bytes.subarray(4 + jl, 4 + jl + hdr.vertexBytes);
  const isrc = bytes.subarray(4 + jl + hdr.vertexBytes, 4 + jl + hdr.vertexBytes + hdr.indexBytes);
  const V = hdr.vertexCount, I = hdr.indexCount, VS = hdr.vertexSize;
  let vraw, indices;
  if (hdr.format === "meshopt") {
    const D = await meshoptDecoder(opts.decoderUrl ?? MESHOPT_DECODER_URL);
    vraw = new Uint8Array(V * VS);
    D.decodeVertexBuffer(vraw, V, VS, vsrc);
    indices = new Uint32Array(I);
    D.decodeIndexBuffer(new Uint8Array(indices.buffer), I, 4, isrc);
  } else if (hdr.format === "gzip") {
    vraw = await gunzip(vsrc);
    indices = new Uint32Array((await gunzip(isrc)).buffer);
  } else throw new Error(`mesh.mo: unknown format ${hdr.format}`);
  const u16 = new Uint16Array(vraw.buffer, vraw.byteOffset, V * VS / 2), i8 = new Int8Array(vraw.buffer, vraw.byteOffset, V * VS);
  const positions = new Float32Array(V * 3), normals = new Float32Array(V * 3), colors = new Uint8Array(V * 3);
  const s = [0, 1, 2].map(k => (hdr.bmax[k] - hdr.bmin[k]) / 65535);
  for (let v = 0; v < V; v++) {
    const w = v * VS / 2, b = v * VS;
    for (let k = 0; k < 3; k++) {
      positions[v * 3 + k] = hdr.bmin[k] + u16[w + k] * s[k];
      normals[v * 3 + k] = i8[b + 8 + k] / 127;
      colors[v * 3 + k] = vraw[b + 12 + k];
    }
  }
  return { positions, normals, colors, indices, vertexCount: V, indexCount: I, bmin: hdr.bmin, bmax: hdr.bmax, header: hdr };
}

export async function loadMeshMO(url, opts = {}) {
  const r = await (opts.fetch ?? fetch)(url);
  if (!r.ok) throw new Error(`mesh.mo: HTTP ${r.status}`);
  return parseMeshMO(await r.arrayBuffer(), opts);
}

// ---------------------------------------------------------------- labels
export async function loadLabels(url, opts = {}) {
  const r = await (opts.fetch ?? fetch)(url);
  if (!r.ok) return null;
  const b = await r.arrayBuffer();
  return new Uint16Array(b, 0, b.byteLength >> 1);
}
