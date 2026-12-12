// Shape analysis of a library model in the browser (module worker, started by views/slice.js): loads STL, OBJ or the
// meshes of a 3MF, then measures what the app's PrintAdvisor looks at – size, contact area on the bed, overhangs and
// flat ceilings, separate parts and thin upright columns. Runs on the phone, the Pi only serves the file.
// Limits: at most MAX_TRIS triangles are read (the rest is skipped, "truncated"); 3MF transforms (rotations made in a
// slicer) are not applied – meshes are measured as stored.

import { listEntries, entryStream } from './zip3mf.js';

const MAX_TRIS = 1_500_000;
const PARTS_MAX_TRIS = 400_000;   // connected parts of an STL/OBJ only up to this size (hash of every vertex)

class Mesh {
  constructor() { this.pos = new Float32Array(9 * 65536); this.obj = new Uint32Array(65536); this.n = 0; this.truncated = false; this.objects = 0; }
  add(o, ax, ay, az, bx, by, bz, cx, cy, cz) {
    if (this.n >= MAX_TRIS) { this.truncated = true; return; }
    if (this.n === this.obj.length) {
      const p = new Float32Array(this.pos.length * 2); p.set(this.pos); this.pos = p;
      const q = new Uint32Array(this.obj.length * 2); q.set(this.obj); this.obj = q;
    }
    const i = this.n * 9;
    const p = this.pos;
    p[i] = ax; p[i + 1] = ay; p[i + 2] = az; p[i + 3] = bx; p[i + 4] = by; p[i + 5] = bz; p[i + 6] = cx; p[i + 7] = cy; p[i + 8] = cz;
    this.obj[this.n] = o;
    this.n++;
    if (o + 1 > this.objects) this.objects = o + 1;
  }
}

async function parseStl(blob, mesh) {
  const head = new Uint8Array(await blob.slice(0, 84).arrayBuffer());
  const count = new DataView(head.buffer).getUint32(80, true);
  if (84 + count * 50 === blob.size) {
    const CHUNK = 50 * 20000;
    for (let off = 84; off < blob.size && !mesh.truncated; off += CHUNK) {
      const dv = new DataView(await blob.slice(off, Math.min(blob.size, off + CHUNK)).arrayBuffer());
      for (let k = 0; k + 50 <= dv.byteLength; k += 50) {
        const f = (j) => dv.getFloat32(k + 12 + 4 * j, true);
        mesh.add(0, f(0), f(1), f(2), f(3), f(4), f(5), f(6), f(7), f(8));
      }
    }
    return;
  }
  const v = [];
  await scanText(blob.stream(), /vertex\s+(\S+)\s+(\S+)\s+(\S+)/g, (m) => {
    v.push(+m[1], +m[2], +m[3]);
    if (v.length === 9) { mesh.add(0, ...v); v.length = 0; }
  });
}

async function parseObj(blob, mesh) {
  const verts = [];
  await scanText(blob.stream(), /^(v|f)\s+([^\r\n]+)/gm, (m) => {
    const parts = m[2].trim().split(/\s+/);
    if (m[1] === 'v') { verts.push(+parts[0], +parts[1], +parts[2]); return; }
    const idx = parts.map((t) => { const n = parseInt(t, 10); return n < 0 ? verts.length / 3 + n : n - 1; });
    for (let k = 1; k + 1 < idx.length; k++) {
      const a = idx[0] * 3, b = idx[k] * 3, c = idx[k + 1] * 3;
      mesh.add(0, verts[a], verts[a + 1], verts[a + 2], verts[b], verts[b + 1], verts[b + 2], verts[c], verts[c + 1], verts[c + 2]);
    }
  });
}

// 3MF: meshes per (file, object id), components and build items with their transforms (rotations and positions a
// slicer stored), composed like the slicer does; every build item becomes its own part.
async function parse3mf(blob, mesh, plate = null) {
  const all = await listEntries(blob);
  // Multi-plate project (Bambu Studio / Orca): only the objects of the chosen plate – all plates together looked
  // like one model larger than the bed.
  let onPlate = null;
  const cfgEntry = [...all.values()].find((e) => /Metadata\/model_settings\.config$/i.test(e.name));
  if (plate && cfgEntry) {
    const plates = [];
    let curPlate = null;
    await scanText(await entryStream(blob, cfgEntry), /<(plate)\b|<metadata\s+key="(plater_id|object_id)"\s+value="(\d+)"/g, (m) => {
      if (m[1] === 'plate') { curPlate = { id: null, objects: new Set() }; plates.push(curPlate); return; }
      if (!curPlate) return;
      if (m[2] === 'plater_id') curPlate.id = Number(m[3]);
      else curPlate.objects.add(m[3]);
    });
    const chosen = plates.find((p) => p.id === plate) ?? plates[plate - 1];
    if (plates.length > 1 && chosen?.objects.size) onPlate = chosen.objects;
  }
  const entries = [...all.values()].filter((e) => /\.model$/i.test(e.name));
  if (!entries.length) throw new Error('Keine 3D-Daten im 3MF.');
  const meshes = new Map();
  const comps = new Map();
  const items = [];
  let total = 0;
  for (const entry of entries) {
    const path = '/' + entry.name.replace(/^\//, '');
    let cur = null, v = [], t = [];
    const flush = () => {
      if (cur && t.length) meshes.set(cur, { v: Float32Array.from(v), t: Uint32Array.from(t) });
      v = []; t = [];
    };
    await scanText(await entryStream(blob, entry), /<(object|vertex|triangle|component|item)\b([^>]*)>/g, (m) => {
      const a = m[2];
      if (m[1] === 'object') { flush(); cur = `${path}#${attr(a, 'id')}`; return; }
      if (m[1] === 'vertex') { v.push(+attr(a, 'x'), +attr(a, 'y'), +attr(a, 'z')); return; }
      if (m[1] === 'triangle') {
        if (total++ < MAX_TRIS) t.push(+attr(a, 'v1'), +attr(a, 'v2'), +attr(a, 'v3'));
        return;
      }
      const ref = `${normPath(attrOr(a, 'p:path', path))}#${attr(a, 'objectid')}`;
      if (m[1] === 'component') {
        if (!comps.has(cur)) comps.set(cur, []);
        comps.get(cur).push({ key: ref, m: matrix(attrOr(a, 'transform', '')) });
      } else if (attrOr(a, 'printable', '1') !== '0' && (!onPlate || onPlate.has(attr(a, 'objectid')))) {
        items.push({ key: ref, m: matrix(attrOr(a, 'transform', '')) });
      }
    });
    flush();
  }
  if (total > MAX_TRIS) mesh.truncated = true;
  const add = (key, M, o, depth) => {
    if (depth > 8) return;
    const me = meshes.get(key);
    if (me) {
      const { v, t } = me;
      const P = (k) => apply(M, v[k * 3], v[k * 3 + 1], v[k * 3 + 2]);
      for (let i = 0; i + 2 < t.length; i += 3) {
        if (Math.max(t[i], t[i + 1], t[i + 2]) * 3 + 2 >= v.length) continue;
        mesh.add(o, ...P(t[i]), ...P(t[i + 1]), ...P(t[i + 2]));
      }
    }
    for (const c of comps.get(key) ?? []) add(c.key, mul(c.m, M), o, depth + 1);
  };
  const roots = items.length ? items : [...meshes.keys()].map((key) => ({ key, m: matrix('') }));
  roots.forEach((it, o) => add(it.key, it.m, o, 0));
}

const normPath = (p) => (p.startsWith('/') ? p : `/${p}`);
function attrOr(s, name, fallback) {
  const m = new RegExp(`(?:^|\\s)${name.replace(':', '\\:')}="([^"]*)"`).exec(s);
  return m ? m[1] : fallback;
}
// 3MF transform "m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32" (row vector: p' = p · M).
function matrix(text) {
  const n = text.trim().split(/\s+/).map(Number);
  return n.length === 12 && n.every(Number.isFinite) ? n : [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0];
}
function apply(M, x, y, z) {
  return [x * M[0] + y * M[3] + z * M[6] + M[9], x * M[1] + y * M[4] + z * M[7] + M[10], x * M[2] + y * M[5] + z * M[8] + M[11]];
}
// First A, then B.
function mul(A, B) {
  const r = [];
  for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) r[i * 3 + j] = A[i * 3] * B[j] + A[i * 3 + 1] * B[3 + j] + A[i * 3 + 2] * B[6 + j];
  const t = apply(B, A[9], A[10], A[11]);
  return [...r, t[0], t[1], t[2]];
}

function attr(s, name) {
  const m = new RegExp(`\\b${name}="([^"]*)"`).exec(s);
  return m ? m[1] : 'NaN';
}

// Text in chunks: complete matches only, the unfinished rest is carried over.
async function scanText(stream, re, onMatch) {
  const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (value) buf += value;
    const cut = done ? buf.length : Math.max(buf.lastIndexOf('>') + 1, buf.lastIndexOf('\n') + 1);
    const part = buf.slice(0, cut);
    buf = buf.slice(cut);
    re.lastIndex = 0;
    for (let m = re.exec(part); m; m = re.exec(part)) onMatch(m);
    if (done) break;
  }
}

// Connected parts of a triangle soup (STL/OBJ): vertices welded at 0.01 mm.
function parts(mesh) {
  const ids = new Map();
  const parent = [];
  const find = (x) => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
  const key = (i) => `${Math.round(mesh.pos[i] * 100)},${Math.round(mesh.pos[i + 1] * 100)},${Math.round(mesh.pos[i + 2] * 100)}`;
  const triRoot = new Uint32Array(mesh.n);
  for (let t = 0; t < mesh.n; t++) {
    const r = [];
    for (let v = 0; v < 3; v++) {
      const k = key(t * 9 + v * 3);
      let id = ids.get(k);
      if (id === undefined) { id = parent.length; parent.push(id); ids.set(k, id); }
      r.push(id);
    }
    const a = find(r[0]);
    for (const x of [r[1], r[2]]) { const b = find(x); if (b !== a) parent[b] = a; }
    triRoot[t] = r[0];
  }
  const comp = new Map();
  for (let t = 0; t < mesh.n; t++) {
    const c = find(triRoot[t]);
    let e = comp.get(c);
    if (!e) comp.set(c, (e = { tris: [] }));
    e.tris.push(t);
  }
  return [...comp.values()].map((c) => c.tris);
}

function bboxOf(mesh, tris) {
  const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  const p = mesh.pos;
  const each = (t) => {
    for (let v = 0; v < 9; v += 3) {
      const i = t * 9 + v;
      for (let d = 0; d < 3; d++) { const x = p[i + d]; if (x < b[d]) b[d] = x; if (x > b[d + 3]) b[d + 3] = x; }
    }
  };
  if (tris) tris.forEach(each); else for (let t = 0; t < mesh.n; t++) each(t);
  return b;
}

function analyze(mesh) {
  if (!mesh.n) throw new Error('Das Modell enthält keine Dreiecke.');
  const p = mesh.pos;
  // Lowest point per object (3MF objects are often centered on their own origin).
  const minZ = new Float64Array(Math.max(1, mesh.objects)).fill(Infinity);
  for (let t = 0; t < mesh.n; t++) {
    const o = mesh.obj[t], i = t * 9;
    minZ[o] = Math.min(minZ[o], p[i + 2], p[i + 5], p[i + 8]);
  }
  let surface = 0, footprint = 0, overhang = 0, ceiling = 0, critical = 0, topFlat = 0, shallow = 0;
  for (let t = 0; t < mesh.n; t++) {
    const i = t * 9;
    const ux = p[i + 3] - p[i], uy = p[i + 4] - p[i + 1], uz = p[i + 5] - p[i + 2];
    const vx = p[i + 6] - p[i], vy = p[i + 7] - p[i + 1], vz = p[i + 8] - p[i + 2];
    const nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
    const len = Math.hypot(nx, ny, nz);
    if (!(len > 0)) continue;
    const area = len / 2, cz = nz / len;
    surface += area;
    const low = Math.min(p[i + 2], p[i + 5], p[i + 8]) - minZ[mesh.obj[t]];
    // Upward faces: flat tops (ironing) and gentle slopes / domes 15–75° from flat, where layers show as steps.
    if (cz > 0.98) topFlat += area;
    else if (cz > 0.26) shallow += area;
    if (cz < -0.98 && low < 0.3) footprint += area;
    else if (cz < -0.82 && low > 0.3) {          // steeper than ~55° from vertical, not on the bed
      overhang += area * -cz;
      if (cz < -0.98) ceiling += area;
      else if (cz < -0.87) critical += area * -cz; // sloped and steeper than 60°: needs support for clean quality
    }
  }
  const box = bboxOf(mesh);
  const size = [box[3] - box[0], box[4] - box[1], box[5] - box[2]];
  // Separate parts: 3MF objects, or welded components of an STL/OBJ (small meshes only).
  let groups = null;
  if (mesh.objects > 1) {
    groups = Array.from({ length: mesh.objects }, () => []);
    for (let t = 0; t < mesh.n; t++) groups[mesh.obj[t]].push(t);
    groups = groups.filter((g) => g.length);
  } else if (mesh.n <= PARTS_MAX_TRIS) {
    groups = parts(mesh).filter((g) => g.length >= 12);
  }
  // Thin upright columns: a part (or the whole model) much taller than wide.
  const columns = [];
  for (const g of groups ?? [null]) {
    const b = bboxOf(mesh, g);
    const w = Math.min(b[3] - b[0], b[4] - b[1]), hgt = b[5] - b[2];
    if (hgt > 30 && w > 0 && w < 20 && hgt / w > 4) columns.push({ d: Math.round(w * 10) / 10, h: Math.round(hgt) });
  }
  return {
    triangles: mesh.n, truncated: mesh.truncated, size: size.map((x) => Math.round(x * 10) / 10),
    surface: Math.round(surface), footprint: Math.round(footprint), overhang: Math.round(overhang), ceiling: Math.round(ceiling), critical: Math.round(critical),
    topFlat: Math.round(topFlat), shallow: Math.round(shallow),
    parts: groups ? groups.length : null, columns,
  };
}

// Thumbnail for the library: shaded view from front-left above, z-buffer, transparent background, PNG.
async function thumbnail(mesh, size = 256) {
  if (typeof OffscreenCanvas === 'undefined') throw new Error('Kein OffscreenCanvas.');
  const p = mesh.pos, n = mesh.n;
  const rz = (-35 * Math.PI) / 180, rx = (55 * Math.PI) / 180;
  const cz = Math.cos(rz), sz = Math.sin(rz), cx = Math.cos(rx), sx = Math.sin(rx);
  const V = new Float32Array(n * 9);
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for (let i = 0; i < n * 9; i += 3) {
    const x = p[i] * cz - p[i + 1] * sz, y = p[i] * sz + p[i + 1] * cz, z = p[i + 2];
    const vy = y * cx - z * sx, vz = y * sx + z * cx;      // tilt: looking down at about 35°
    V[i] = x; V[i + 1] = -vz; V[i + 2] = vy;               // screen x, screen y (up = -), depth (bigger = farther)
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (-vz < minY) minY = -vz; if (-vz > maxY) maxY = -vz;
  }
  const scale = (size * 0.9) / Math.max(maxX - minX, maxY - minY, 1e-6);
  const ox = (size - (maxX - minX) * scale) / 2, oy = (size - (maxY - minY) * scale) / 2;
  const zbuf = new Float32Array(size * size).fill(Infinity);
  const img = new ImageData(size, size);
  const L = [-0.4, -0.7, 0.6]; const ll = Math.hypot(...L);
  for (let t = 0; t < n; t++) {
    const i = t * 9;
    const ax = (V[i] - minX) * scale + ox, ay = (V[i + 1] - minY) * scale + oy, az = V[i + 2];
    const bx = (V[i + 3] - minX) * scale + ox, by = (V[i + 4] - minY) * scale + oy, bz = V[i + 5];
    const qx = (V[i + 6] - minX) * scale + ox, qy = (V[i + 7] - minY) * scale + oy, qz = V[i + 8];
    const area = (bx - ax) * (qy - ay) - (qx - ax) * (by - ay);
    if (Math.abs(area) < 1e-9) continue;
    // Normal in view space for shading
    const ux = V[i + 3] - V[i], uy = V[i + 4] - V[i + 1], uz = V[i + 5] - V[i + 2];
    const wx = V[i + 6] - V[i], wy = V[i + 7] - V[i + 1], wz = V[i + 8] - V[i + 2];
    let nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx;
    const nl = Math.hypot(nx, ny, nz) || 1; nx /= nl; ny /= nl; nz /= nl;
    if (nz > 0) { nx = -nx; ny = -ny; nz = -nz; }          // face the viewer
    const lam = Math.max(0, -(nx * L[0] + ny * L[1] + nz * L[2]) / ll);
    const shade = 0.35 + 0.65 * lam;
    const r = Math.round(175 * shade + 30), g = Math.round(190 * shade + 30), b = Math.round(210 * shade + 35);
    const x0 = Math.max(0, Math.floor(Math.min(ax, bx, qx))), x1 = Math.min(size - 1, Math.ceil(Math.max(ax, bx, qx)));
    const y0 = Math.max(0, Math.floor(Math.min(ay, by, qy))), y1 = Math.min(size - 1, Math.ceil(Math.max(ay, by, qy)));
    for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) {
        const px = x + 0.5, py = y + 0.5;
        const w0 = ((bx - px) * (qy - py) - (qx - px) * (by - py)) / area;
        const w1 = ((qx - px) * (ay - py) - (ax - px) * (qy - py)) / area;
        const w2 = 1 - w0 - w1;
        if (w0 < 0 || w1 < 0 || w2 < 0) continue;
        const z = w0 * az + w1 * bz + w2 * qz;
        const k = y * size + x;
        if (z >= zbuf[k]) continue;
        zbuf[k] = z;
        img.data[k * 4] = r; img.data[k * 4 + 1] = g; img.data[k * 4 + 2] = b; img.data[k * 4 + 3] = 255;
      }
    }
  }
  const canvas = new OffscreenCanvas(size, size);
  canvas.getContext('2d').putImageData(img, 0, 0);
  return (await canvas.convertToBlob({ type: 'image/png' })).arrayBuffer();
}

// ---------- placement (views/placement.js): one worker keeps the meshes of the plate ----------

const meshes = new Map();   // itemId → Mesh

// R·v with a row-major 3×3 matrix
function rot(M, x, y, z) { return [M[0] * x + M[1] * y + M[2] * z, M[3] * x + M[4] * y + M[5] * z, M[6] * x + M[7] * y + M[8] * z]; }

// Rotation that turns unit vector a onto b (Rodrigues), row-major.
function aligning(ax, ay, az, bx, by, bz) {
  const vx = ay * bz - az * by, vy = az * bx - ax * bz, vz = ax * by - ay * bx;
  const c = ax * bx + ay * by + az * bz;
  if (c < -0.999999) {   // opposite: half turn about an axis perpendicular to a
    const px = Math.abs(ax) < 0.9 ? 1 : 0, py = px ? 0 : 1;
    let ux = ay * 0 - az * py, uy = az * px - ax * 0, uz = ax * py - ay * px;
    const l = Math.hypot(ux, uy, uz); ux /= l; uy /= l; uz /= l;
    return [2 * ux * ux - 1, 2 * ux * uy, 2 * ux * uz, 2 * uy * ux, 2 * uy * uy - 1, 2 * uy * uz, 2 * uz * ux, 2 * uz * uy, 2 * uz * uz - 1];
  }
  const k = 1 / (1 + c);
  return [1 - k * (vy * vy + vz * vz), -vz + k * vx * vy, vy + k * vx * vz,
    vz + k * vx * vy, 1 - k * (vx * vx + vz * vz), -vx + k * vy * vz,
    -vy + k * vx * vz, vx + k * vy * vz, 1 - k * (vx * vx + vy * vy)];
}

// The app's Mesh.lyingFaces: flat faces the part can lie on, best first (much contact, little overhang).
function lyingFaces(mesh, limit = 5, supportAngle = 30) {
  const p = mesh.pos, n = mesh.n;
  const nrm = new Float32Array(n * 3), area = new Float32Array(n);
  const groups = new Map();
  for (let t = 0; t < n; t++) {
    const i = t * 9;
    const ux = p[i + 3] - p[i], uy = p[i + 4] - p[i + 1], uz = p[i + 5] - p[i + 2];
    const wx = p[i + 6] - p[i], wy = p[i + 7] - p[i + 1], wz = p[i + 8] - p[i + 2];
    const cx = uy * wz - uz * wy, cy = uz * wx - ux * wz, cz = ux * wy - uy * wx;
    const l = Math.hypot(cx, cy, cz);
    const a = l / 2;
    if (a < 1e-9) continue;
    nrm[t * 3] = cx / l; nrm[t * 3 + 1] = cy / l; nrm[t * 3 + 2] = cz / l; area[t] = a;
    const key = `${Math.round(cx / l * 50)},${Math.round(cy / l * 50)},${Math.round(cz / l * 50)}`;
    const g = groups.get(key);
    if (!g) groups.set(key, { area: a, best: a, n: [cx / l, cy / l, cz / l] });
    else { g.area += a; if (a > g.best) { g.best = a; g.n = [cx / l, cy / l, cz / l]; } }
  }
  const threshold = Math.cos(Math.max(5, Math.min(85, supportAngle)) * Math.PI / 180);
  const out = [];
  for (const g of [...groups.values()].sort((a, b) => b.area - a.area).slice(0, 24)) {
    const [nx, ny, nz] = g.n;
    let top = -Infinity, bottom = Infinity;
    for (let i = 0; i < n * 9; i += 3) { const d = p[i] * nx + p[i + 1] * ny + p[i + 2] * nz; if (d > top) top = d; if (d < bottom) bottom = d; }
    const R = aligning(nx, ny, nz, 0, 0, -1);
    let contact = 0, overhang = 0;
    for (let t = 0; t < n; t++) {
      if (!area[t]) continue;
      const i = t * 9;
      const da = p[i] * nx + p[i + 1] * ny + p[i + 2] * nz, db = p[i + 3] * nx + p[i + 4] * ny + p[i + 5] * nz, dc = p[i + 6] * nx + p[i + 7] * ny + p[i + 8] * nz;
      const fx = nrm[t * 3], fy = nrm[t * 3 + 1], fz = nrm[t * 3 + 2];
      if (fx * nx + fy * ny + fz * nz > 0.999 && top - Math.min(da, db, dc) < 0.05) { contact += area[t]; continue; }
      const down = -(R[6] * fx + R[7] * fy + R[8] * fz);
      if (down > threshold && top - Math.max(da, db, dc) > 0.3) overhang += area[t] * down;
    }
    if (contact > 1) out.push({ R, contact: Math.round(contact), height: Math.round((top - bottom) * 10) / 10, overhang: Math.round(overhang) });
  }
  out.sort((a, b) => (Math.min(b.contact, 2000) - 2 * b.overhang) - (Math.min(a.contact, 2000) - 2 * a.overhang));
  return out.slice(0, limit);
}

// Footprint after the matrix M: convex hull of the vertices seen from above, relative to the centre of the box, and
// the box size. Akl–Toussaint filter, then monotone chain.
function footprint(mesh, M) {
  const p = mesh.pos, n3 = mesh.n * 3;
  const xs = new Float32Array(n3), ys = new Float32Array(n3);
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity, z0 = Infinity, z1 = -Infinity;
  for (let k = 0; k < n3; k++) {
    const i = k * 3;
    const x = M[0] * p[i] + M[1] * p[i + 1] + M[2] * p[i + 2], y = M[3] * p[i] + M[4] * p[i + 1] + M[5] * p[i + 2], z = M[6] * p[i] + M[7] * p[i + 1] + M[8] * p[i + 2];
    xs[k] = x; ys[k] = y;
    if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; if (z < z0) z0 = z; if (z > z1) z1 = z;
  }
  // extreme points in 8 directions
  const dirs = [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1]];
  const ext = dirs.map(([a, b]) => { let best = -Infinity, k0 = 0; for (let k = 0; k < n3; k++) { const d = a * xs[k] + b * ys[k]; if (d > best) { best = d; k0 = k; } } return [xs[k0], ys[k0]]; });
  const poly = hull(ext);
  const inside = (x, y) => {   // strictly inside the convex octagon
    for (let i = 0; i < poly.length; i++) {
      const [ax, ay] = poly[i], [bx, by] = poly[(i + 1) % poly.length];
      if ((bx - ax) * (y - ay) - (by - ay) * (x - ax) <= 1e-9) return false;
    }
    return true;
  };
  const cand = [];
  const seen = new Set();
  for (let k = 0; k < n3; k++) {
    if (poly.length >= 3 && inside(xs[k], ys[k])) continue;
    const key = `${Math.round(xs[k] * 20)},${Math.round(ys[k] * 20)}`;
    if (seen.has(key)) continue;
    seen.add(key); cand.push([xs[k], ys[k]]);
  }
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  return { hull: hull(cand).map(([x, y]) => [Math.round((x - cx) * 100) / 100, Math.round((y - cy) * 100) / 100]),
    size: [x1 - x0, y1 - y0, z1 - z0].map((v) => Math.round(v * 10) / 10) };
}

function hull(pts) {
  if (pts.length < 3) return pts.slice();
  const P = pts.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [], upper = [];
  for (const q of P) { while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop(); lower.push(q); }
  for (let i = P.length - 1; i >= 0; i--) { const q = P[i]; while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop(); upper.push(q); }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}

async function placeMessage(d) {
  if (d.mode === 'place') {
    const res = await fetch(d.url, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`Datei nicht lesbar (HTTP ${res.status}).`);
    const blob = await res.blob();
    const mesh = new Mesh();
    if (d.format === 'stl') await parseStl(blob, mesh); else await parseObj(blob, mesh);
    if (!mesh.n) throw new Error('Das Modell enthält keine Dreiecke.');
    meshes.set(d.id, mesh);
    self.postMessage({ ok: true, mode: 'place', id: d.id, faces: lyingFaces(mesh, 5, d.supportAngle ?? 30), truncated: mesh.truncated });
    return;
  }
  const mesh = meshes.get(d.id);
  if (!mesh) throw new Error('Modell nicht geladen.');
  self.postMessage({ ok: true, mode: 'hull', id: d.id, req: d.req, ...footprint(mesh, d.matrix) });
}

self.onmessage = async (e) => {
  const { url, format, mode } = e.data;
  if (mode === 'place' || mode === 'hull') {
    try { await placeMessage(e.data); } catch (err) { self.postMessage({ ok: false, mode, id: e.data.id, req: e.data.req, error: String(err?.message || err) }); }
    return;
  }
  try {
    const res = await fetch(url, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`Datei nicht lesbar (HTTP ${res.status}).`);
    const blob = await res.blob();
    const mesh = new Mesh();
    if (format === 'stl') await parseStl(blob, mesh);
    else if (format === 'obj') await parseObj(blob, mesh);
    else await parse3mf(blob, mesh, Number.isInteger(e.data.plate) ? e.data.plate : null);
    if (mode === 'thumbnail') {
      const png = await thumbnail(mesh);
      self.postMessage({ ok: true, png }, [png]);
      return;
    }
    // Placed on the slice page: analyse the model as it will lie on the bed (rotation/tilt/scale of the placement).
    if (Array.isArray(e.data.matrix) && e.data.matrix.length === 9 && mesh.n) {
      const M = e.data.matrix, p = mesh.pos;
      for (let i = 0; i < mesh.n * 9; i += 3) {
        const x = p[i], y = p[i + 1], z = p[i + 2];
        p[i] = M[0] * x + M[1] * y + M[2] * z; p[i + 1] = M[3] * x + M[4] * y + M[5] * z; p[i + 2] = M[6] * x + M[7] * y + M[8] * z;
      }
    }
    const result = analyze(mesh);
    // Lying faces of the (possibly turned) model: the slice sheet suggests a better one when it stands badly.
    if (format !== '3mf' && mesh.n) result.faces = lyingFaces(mesh, 3);
    self.postMessage({ ok: true, result });
  } catch (err) {
    self.postMessage({ ok: false, error: String(err?.message || err) });
  }
};
