// 3D preview "So wird es fertig" (API.md 19.3/19.4, DESIGN.md 3.20) – one renderer for the hub and the public viewer.
// Reads the compact MSPV v1 binary (outer-wall polylines per layer), draws it with three.js as line segments: the
// part printed so far in the filament colour, the rest ghosted, plus the build plate outline with a 10 mm grid.
// Own small touch/mouse controls (orbit, pinch zoom, two-finger pan, double tap = start view); drawing happens only
// on change and only while the stage is visible. No texts or paths of the hub in here – callers add labels/overlays.

import * as THREE from './three.module.min.js';

const DEG = Math.PI / 180;
const START = { az: -35 * DEG, el: 30 * DEG };
const FOV = 35;

// ---------- MSPV v1 ----------

export function parseMSPV(buffer) {
  if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < 64) throw new Error('preview: too short');
  const dv = new DataView(buffer);
  const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
  if (magic !== 'MSPV' || dv.getUint16(4, true) !== 1) throw new Error('preview: not MSPV v1');
  const flags = dv.getUint16(6, true);
  const layerCount = dv.getUint32(8, true);
  const runCount = dv.getUint32(12, true);
  const pointCount = dv.getUint32(16, true);
  const segmentCount = dv.getUint32(20, true);
  const f = (o) => dv.getFloat32(o, true);
  const plate = { minX: f(24), minY: f(28), maxX: f(32), maxY: f(36) };
  const height = f(40);
  const x0 = f(44);
  const y0 = f(48);
  const step = f(52);
  const runsOff = 64 + 12 * layerCount;
  const pointsOff = runsOff + 4 * runCount;
  if (pointsOff + 4 * pointCount > buffer.byteLength || segmentCount !== pointCount - runCount || !(step > 0)) throw new Error('preview: inconsistent header');
  const layerZ = new Float32Array(layerCount);
  const layerRun = new Uint32Array(layerCount);
  const layerSeg = new Uint32Array(layerCount);
  for (let i = 0; i < layerCount; i++) {
    const o = 64 + 12 * i;
    layerZ[i] = f(o);
    layerRun[i] = dv.getUint32(o + 4, true);
    layerSeg[i] = dv.getUint32(o + 8, true);
  }
  const runPoints = new Uint32Array(runCount);
  const runTool = new Uint8Array(runCount);
  const runKind = new Uint8Array(runCount);   // 0 outer wall, 1 top/bottom surface (spare byte, 0 in older files)
  let sum = 0;
  for (let r = 0; r < runCount; r++) {
    const n = dv.getUint16(runsOff + 4 * r, true);
    if (n < 2) throw new Error('preview: run with fewer than 2 points');
    runPoints[r] = n;
    runTool[r] = dv.getUint8(runsOff + 4 * r + 2);
    runKind[r] = dv.getUint8(runsOff + 4 * r + 3);
    sum += n;
  }
  if (sum !== pointCount) throw new Error('preview: point count mismatch');
  for (let i = 1; i < layerCount; i++) if (layerRun[i] < layerRun[i - 1] || layerSeg[i] < layerSeg[i - 1]) throw new Error('preview: layer table not ascending');
  const q = new Uint16Array(buffer, pointsOff, 2 * pointCount);
  return { flags, layerCount, runCount, pointCount, segmentCount, plate, height, x0, y0, step, layerZ, layerRun, layerSeg, runPoints, runTool, runKind, q };
}

// ---------- viewer ----------

const toColor = (hex, fallback = '#0A84FF') => {
  const c = new THREE.Color();
  try { c.set(/^#[0-9a-f]{6}$/i.test(hex ?? '') ? hex : fallback); } catch { c.set(fallback); }
  return c;
};

export function createPreview(host, { maxPixelRatio = 2 } = {}) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  } catch {
    throw new Error('webgl');
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, maxPixelRatio));
  renderer.setClearColor(0x000000, 0);
  const canvas = renderer.domElement;
  canvas.className = 'pv-canvas';
  host.append(canvas);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FOV, 1, 0.5, 5000);
  camera.up.set(0, 0, 1);

  const plateGroup = new THREE.Group();
  scene.add(plateGroup);
  const plateMat = new THREE.LineBasicMaterial({ color: 0x3c3c43, transparent: true, opacity: 0.3, depthWrite: false });
  const gridMat = new THREE.LineBasicMaterial({ color: 0x3c3c43, transparent: true, opacity: 0.12, depthWrite: false });
  const printedMat = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide });
  const ghostMat = new THREE.LineBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.12, depthWrite: false });

  let data = null;
  let gPrinted = null;
  let gGhost = null;
  let colorAttr = null;
  let colorKey = '';
  let cur = -1;
  let bbox = null;
  let band = null;          // red: the paths printed so far in the current layer { mesh, layer, width, count }
  const view = { az: START.az, el: START.el, dist: 300, target: new THREE.Vector3(), radius: 100 };

  // ----- drawing on demand -----
  let disposed = false;
  let visible = true;
  let pending = false;
  let dirty = true;
  const draw = () => {
    pending = false;
    if (!visible || disposed) { dirty = true; return; }
    dirty = false;
    renderer.render(scene, camera);
  };
  const requestRender = () => { if (!pending && !disposed) { pending = true; requestAnimationFrame(draw); } };

  function placeCamera() {
    const ce = Math.cos(view.el);
    camera.position.set(
      view.target.x + view.dist * Math.sin(view.az) * ce,
      view.target.y - view.dist * Math.cos(view.az) * ce,
      view.target.z + view.dist * Math.sin(view.el));
    camera.near = Math.max(0.1, view.dist / 200);
    camera.far = view.dist + view.radius * 20 + 2000;
    camera.lookAt(view.target);
    camera.updateProjectionMatrix();
    if (band && band.count > 0) setBand(band.layer, band.count);    // zoom: keep the bands at least 2 px wide
    requestRender();
  }

  function fitDistance() {
    const vf = (FOV * DEG) / 2;
    const hf = Math.atan(Math.tan(vf) * Math.max(0.2, camera.aspect));
    return (view.radius * 1.08) / Math.sin(Math.min(vf, hf));
  }

  function home() {
    const b = bbox ?? { minX: 0, minY: 0, maxX: 200, maxY: 200, minZ: 0, maxZ: 0 };
    view.target.set((b.minX + b.maxX) / 2, (b.minY + b.maxY) / 2, (b.minZ + b.maxZ) / 2);
    const dx = b.maxX - b.minX, dy = b.maxY - b.minY, dz = b.maxZ - b.minZ;
    view.radius = Math.max(12, 0.5 * Math.hypot(dx, dy, dz));
    view.az = START.az;
    view.el = START.el;
    view.dist = fitDistance();
    placeCamera();
  }

  function resize() {
    const w = Math.max(1, host.clientWidth);
    const h = Math.max(1, host.clientHeight);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    if (band && band.count > 0) setBand(band.layer, band.count);
    requestRender();
  }
  const ro = new ResizeObserver(resize);
  ro.observe(host);
  const io = new IntersectionObserver((entries) => {
    visible = entries.some((e) => e.isIntersecting);
    if (visible && dirty) requestRender();
  });
  io.observe(host);

  // ----- plate -----
  function buildPlate(p) {
    for (const o of [...plateGroup.children]) { o.geometry.dispose(); plateGroup.remove(o); }
    if (!(p.maxX > p.minX && p.maxY > p.minY)) return;
    const outline = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(p.minX, p.minY, 0), new THREE.Vector3(p.maxX, p.minY, 0),
      new THREE.Vector3(p.maxX, p.maxY, 0), new THREE.Vector3(p.minX, p.maxY, 0)]);
    plateGroup.add(new THREE.LineLoop(outline, plateMat));
    const pts = [];
    for (let x = Math.ceil(p.minX / 10) * 10; x < p.maxX; x += 10) if (x > p.minX) pts.push(x, p.minY, 0, x, p.maxY, 0);
    for (let y = Math.ceil(p.minY / 10) * 10; y < p.maxY; y += 10) if (y > p.minY) pts.push(p.minX, y, 0, p.maxX, y, 0);
    const grid = new THREE.BufferGeometry();
    grid.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
    plateGroup.add(new THREE.LineSegments(grid, gridMat));
  }

  // ----- model -----
  let printedObj = null;
  let ghostObj = null;
  let segIdx = null;         // point indices of every segment (2 per segment)
  let shade = null;          // per segment: brightness 0–255 from its direction (fixed light, flat shading)
  let ghostBefore = null;    // per layer: wall segments of the ghost before it
  function load(buffer) {
    const d = parseMSPV(buffer);
    clearModel();
    const pos = new Float32Array(d.pointCount * 3);
    const idx = new Uint32Array(d.segmentCount * 2);
    let p = 0;
    let s = 0;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (let L = 0; L < d.layerCount; L++) {
      const z = d.layerZ[L];
      const end = L + 1 < d.layerCount ? d.layerRun[L + 1] : d.runCount;
      for (let r = d.layerRun[L]; r < end; r++) {
        const n = d.runPoints[r];
        for (let i = 0; i < n; i++) {
          const k = p + i;
          const x = d.x0 + d.q[2 * k] * d.step;
          const y = d.y0 + d.q[2 * k + 1] * d.step;
          pos[3 * k] = x; pos[3 * k + 1] = y; pos[3 * k + 2] = z;
          if (x < minX) minX = x; if (x > maxX) maxX = x;
          if (y < minY) minY = y; if (y > maxY) maxY = y;
          if (i < n - 1) { idx[2 * s] = k; idx[2 * s + 1] = k + 1; s++; }
        }
        p += n;
      }
    }
    if (s !== d.segmentCount || p !== d.pointCount) throw new Error('preview: layer table does not cover the runs');
    // first point of every run (nozzle marker: which path of the layer is being printed)
    runStart = new Uint32Array(d.runCount + 1);
    for (let r = 0, k = 0; r < d.runCount; r++) { runStart[r] = k; k += d.runPoints[r]; }
    runStart[d.runCount] = p;
    positions = pos;
    segIdx = idx;
    // Printed part: the outer walls as closed surfaces – every segment a vertical strip one layer tall, shaded by its
    // direction. 1-px lines looked like a wire frame, not like the print (2026-12-14). The rest stays a faint line ghost.
    const S = d.segmentCount;
    const segKind = new Uint8Array(S);
    for (let r = 0, g = 0; r < d.runCount; r++) for (let i = 0; i + 1 < d.runPoints[r]; i++, g++) segKind[g] = d.runKind[r];
    const wPos = new Float32Array(S * 12);
    const wIdx = new Uint32Array(S * 6);
    shade = new Uint8Array(S);
    const LX = 0.6, LY = -0.8;
    for (let L = 0; L < d.layerCount; L++) {
      const z = d.layerZ[L];
      const hgt = Math.min(0.6, Math.max(0.08, L ? z - d.layerZ[L - 1] : z));
      const s1 = L + 1 < d.layerCount ? d.layerSeg[L + 1] : S;
      for (let g = d.layerSeg[L]; g < s1; g++) {
        const a = 3 * idx[2 * g], b = 3 * idx[2 * g + 1], o = 12 * g;
        const ax = pos[a], ay = pos[a + 1], bx = pos[b], by = pos[b + 1];
        const l = Math.hypot(bx - ax, by - ay) || 1;
        const dirLight = Math.abs(((by - ay) * LX - (bx - ax) * LY) / l);
        if (segKind[g] === 1) {
          // top/bottom surface: a flat strip as wide as the line, just under the layer top – the hatching shows
          const nx = (-(by - ay) / l) * 0.22, ny = ((bx - ax) / l) * 0.22, zt = z - 0.02;
          wPos[o] = ax + nx; wPos[o + 1] = ay + ny; wPos[o + 2] = zt;
          wPos[o + 3] = bx + nx; wPos[o + 4] = by + ny; wPos[o + 5] = zt;
          wPos[o + 6] = bx - nx; wPos[o + 7] = by - ny; wPos[o + 8] = zt;
          wPos[o + 9] = ax - nx; wPos[o + 10] = ay - ny; wPos[o + 11] = zt;
          shade[g] = Math.round(255 * (0.78 + 0.16 * dirLight));
        } else {
          wPos[o] = ax; wPos[o + 1] = ay; wPos[o + 2] = z;
          wPos[o + 3] = bx; wPos[o + 4] = by; wPos[o + 5] = z;
          wPos[o + 6] = bx; wPos[o + 7] = by; wPos[o + 8] = z - hgt;
          wPos[o + 9] = ax; wPos[o + 10] = ay; wPos[o + 11] = z - hgt;
          shade[g] = Math.round(255 * (0.5 + 0.5 * dirLight));
        }
        const v = 4 * g, q = 6 * g;
        wIdx[q] = v; wIdx[q + 1] = v + 1; wIdx[q + 2] = v + 2; wIdx[q + 3] = v; wIdx[q + 4] = v + 2; wIdx[q + 5] = v + 3;
      }
    }
    colorAttr = new THREE.BufferAttribute(new Uint8Array(S * 12), 3, true);
    gPrinted = new THREE.BufferGeometry();
    gPrinted.setAttribute('position', new THREE.BufferAttribute(wPos, 3));
    gPrinted.setAttribute('color', colorAttr);
    gPrinted.setIndex(new THREE.BufferAttribute(wIdx, 1));
    // ghost (not yet printed): only the outer walls – the hatching of coming surfaces made the outline unreadable
    ghostBefore = new Uint32Array(d.layerCount + 1);
    let nWall = 0;
    for (let g = 0; g < S; g++) if (!segKind[g]) nWall++;
    const gIdx = new Uint32Array(nWall * 2);
    for (let L = 0, w = 0; L < d.layerCount; L++) {
      ghostBefore[L] = w;
      const s1 = L + 1 < d.layerCount ? d.layerSeg[L + 1] : S;
      for (let g = d.layerSeg[L]; g < s1; g++) if (!segKind[g]) { gIdx[2 * w] = idx[2 * g]; gIdx[2 * w + 1] = idx[2 * g + 1]; w++; }
    }
    ghostBefore[d.layerCount] = nWall;
    gGhost = new THREE.BufferGeometry();
    gGhost.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    gGhost.setIndex(new THREE.BufferAttribute(gIdx, 1));
    printedObj = new THREE.Mesh(gPrinted, printedMat);
    ghostObj = new THREE.LineSegments(gGhost, ghostMat);
    printedObj.frustumCulled = false;
    ghostObj.frustumCulled = false;
    scene.add(printedObj, ghostObj);
    data = d;
    let minZ = d.layerCount ? d.layerZ[0] : 0;
    let maxZ = 0;
    for (let L = 0; L < d.layerCount; L++) { if (d.layerZ[L] > maxZ) maxZ = d.layerZ[L]; if (d.layerZ[L] < minZ) minZ = d.layerZ[L]; }
    bbox = Number.isFinite(minX) ? { minX, minY, maxX, maxY, minZ: Math.min(0, minZ), maxZ } : { ...d.plate, minZ: 0, maxZ: d.height || 10 };
    buildPlate(d.plate);
    colorKey = '';
    applyColors(lastColors.primary, lastColors.heads);
    applyLayer(cur);
    home();
    return { layerCount: d.layerCount, segments: d.segmentCount, flags: d.flags };
  }

  function clearModel() {
    if (printedObj) scene.remove(printedObj);
    if (ghostObj) scene.remove(ghostObj);
    dropBand();
    gPrinted?.dispose();
    gGhost?.dispose();
    printedObj = ghostObj = gPrinted = gGhost = colorAttr = data = segIdx = shade = null;
    anim = null;
    clearRecent();          // highlighted paths belong to the old file
    lastFound = null;
  }

  // ----- colours and layer -----
  const lastColors = { primary: null, heads: null };
  function applyColors(primary, heads) {
    lastColors.primary = primary;
    lastColors.heads = heads;
    if (!data || !colorAttr) return;
    const key = JSON.stringify([primary, heads]);
    if (key === colorKey) return;
    colorKey = key;
    const base = toColor(primary);
    const cache = new Map();
    const colorFor = (t) => {
      if (!cache.has(t)) {
        const hex = t !== 255 && Array.isArray(heads) ? heads[t] : null;
        const c = hex ? toColor(hex, primary) : base;
        cache.set(t, [Math.round(c.r * 255), Math.round(c.g * 255), Math.round(c.b * 255)]);
      }
      return cache.get(t);
    };
    const arr = colorAttr.array;
    let g = 0;
    for (let r = 0; r < data.runCount; r++) {
      const c = colorFor(data.runTool[r]);
      // dark filament (black PETG) would vanish: shade around a lifted base so the walls stay readable
      const lift = Math.max(0, 70 - Math.max(c[0], c[1], c[2]));
      const n = data.runPoints[r];
      for (let i = 0; i + 1 < n; i++, g++) {
        const f = shade[g] / 255;
        const flat = data.runKind[r] === 1;
        for (let v = 0; v < 4; v++) {
          const ff = v < 2 || flat ? f : f * 0.78;   // walls: lower edge a bit darker, the layers read as layers
          const o = 3 * (4 * g + v);
          arr[o] = Math.min(255, (c[0] + lift) * ff); arr[o + 1] = Math.min(255, (c[1] + lift) * ff); arr[o + 2] = Math.min(255, (c[2] + lift) * ff);
        }
      }
    }
    colorAttr.needsUpdate = true;
    requestRender();
  }

  function layerFor({ layer, z, progress } = {}) {
    if (!data || !data.layerCount) return -1;
    const n = data.layerCount;
    if (Number.isFinite(layer) && layer >= 1) return Math.min(n - 1, Math.floor(layer) - 1);
    if (Number.isFinite(z) && z > 0) {
      let found = -1;
      for (let i = 0; i < n; i++) if (data.layerZ[i] <= z + 0.001) found = i;
      return found;
    }
    if (Number.isFinite(progress) && progress > 0) return Math.min(n - 1, Math.floor(progress * n));
    return -1;
  }

  // ----- nozzle: where it is now, the path it is printing and everything printed before it in this layer -----
  // The preview holds the outer walls in print order: the segments from the start of the layer up to the nozzle are
  // the ones printed so far – red, from the beginning again on every new layer. While the nozzle is elsewhere
  // (infill, the other head) the last known state stays. The path being drawn right now is a thick red tube.
  let runStart = null, positions = null, nozzle = null, pathLine = null;
  let lastFound = null;     // { layer, run, k }
  const nozzleMat = new THREE.MeshBasicMaterial({ color: 0xff3b30, depthTest: false, transparent: true });
  const pathMat = new THREE.MeshBasicMaterial({ color: 0xff3b30, depthTest: false, transparent: true, opacity: 0.95 });

  // Red bands as wide as the printed line (0.45 mm, outer wall of a 0.4 mm nozzle), never thinner than 2 px on screen:
  // a 1 px line looked much thinner than the print. Built once per layer (and again when the zoom changes the width a
  // lot), the draw range shows the segments printed so far. Ends pushed out by half a width close the corners.
  const LINE_W = 0.45;
  const MIN_PX = 3;
  // yellow, not red: only the nozzle is red, so "printed in this layer" and "the nozzle is here" never look alike
  const bandMat = new THREE.MeshBasicMaterial({ color: 0xffd60a, depthTest: false, transparent: true, opacity: 0.9, side: THREE.DoubleSide });
  const bandWidth = () => Math.max(LINE_W, (MIN_PX * 2 * view.dist * Math.tan((FOV * DEG) / 2)) / Math.max(1, host.clientHeight));
  function dropBand() {
    if (!band) return;
    scene.remove(band.mesh);
    band.mesh.geometry.dispose();
    band = null;
  }
  function buildBand(layer, w) {
    dropBand();
    const first = data.layerSeg[layer];
    const n = (layer + 1 < data.layerCount ? data.layerSeg[layer + 1] : data.segmentCount) - first;
    const pos = new Float32Array(n * 12);
    const ind = new Uint32Array(n * 6);
    const hw = w / 2;
    for (let s = 0; s < n; s++) {
      const a = 3 * segIdx[2 * (first + s)], b = 3 * segIdx[2 * (first + s) + 1];
      const ax = positions[a], ay = positions[a + 1], bx = positions[b], by = positions[b + 1], z = positions[a + 2] + 0.01;
      const l = Math.hypot(bx - ax, by - ay) || 1;
      const ex = ((bx - ax) / l) * hw, ey = ((by - ay) / l) * hw;      // along the path
      const o = 12 * s;
      pos[o] = ax - ex - ey; pos[o + 1] = ay - ey + ex; pos[o + 2] = z;
      pos[o + 3] = ax - ex + ey; pos[o + 4] = ay - ey - ex; pos[o + 5] = z;
      pos[o + 6] = bx + ex + ey; pos[o + 7] = by + ey - ex; pos[o + 8] = z;
      pos[o + 9] = bx + ex - ey; pos[o + 10] = by + ey + ex; pos[o + 11] = z;
      const v = 4 * s, q = 6 * s;
      ind[q] = v; ind[q + 1] = v + 1; ind[q + 2] = v + 2; ind[q + 3] = v; ind[q + 4] = v + 2; ind[q + 5] = v + 3;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
    g.setIndex(new THREE.BufferAttribute(ind, 1));
    const mesh = new THREE.Mesh(g, bandMat);
    mesh.frustumCulled = false;
    mesh.renderOrder = 8;
    scene.add(mesh);
    band = { mesh, layer, width: w, count: 0 };
  }
  function setBand(layer, count) {
    if (layer == null || !data || !segIdx) { if (band) { band.count = 0; band.mesh.geometry.setDrawRange(0, 0); } return; }
    const w = bandWidth();
    if (!band || band.layer !== layer || Math.abs(Math.log(w / band.width)) > 0.25) buildBand(layer, w);
    band.count = count;
    band.mesh.geometry.setDrawRange(0, count * 6);
  }
  // red: segments of `layer` from its first one up to (and including) the segment that starts at point k of run r
  // The printer reports the nozzle only every 1–5 s: instead of jumping, the band grows and the nozzle glides along
  // the wall from the last report to this one, spread over the time between reports (one report behind, but smooth).
  let anim = null;           // { layer, from, to, t0, dur, endPos }
  let lastReport = 0;
  const segPoint = (g, t) => {
    const a = 3 * segIdx[2 * g], b = 3 * segIdx[2 * g + 1];
    return [positions[a] + t * (positions[b] - positions[a]), positions[a + 1] + t * (positions[b + 1] - positions[a + 1]), positions[a + 2]];
  };
  function tick() {
    if (!anim || disposed) return;
    const t = Math.min(1, (performance.now() - anim.t0) / anim.dur);
    const e = t * t * (3 - 2 * t) * 0.35 + t * 0.65;       // nearly even, a little ease
    const c = anim.from + (anim.to - anim.from) * e;
    const whole = Math.floor(c);
    setBand(anim.layer, whole);
    if (nozzle && data) {
      const first = data.layerSeg[anim.layer];
      const g = first + whole;
      const last = (anim.layer + 1 < data.layerCount ? data.layerSeg[anim.layer + 1] : data.segmentCount) - 1;
      if (t >= 1 && anim.endPos) nozzle.position.set(...anim.endPos);
      else if (g <= last) nozzle.position.set(...segPoint(g, c - whole));
    }
    renderer.render(scene, camera);
    if (t < 1) requestAnimationFrame(tick); else anim = null;
  }
  function showLayerDone(layer, r, k, endPos = null) {
    if (layer == null) { anim = null; setBand(null); return; }
    const first = data.layerSeg[layer];
    const upTo = k - r + 1;                    // segments before run r = runStart[r] - r
    const target = Math.max(0, upTo - first);
    const now = performance.now();
    const gap = now - lastReport;
    lastReport = now;
    const from = anim && anim.layer === layer ? anim.from + (anim.to - anim.from) * Math.min(1, (now - anim.t0) / anim.dur)
      : band && band.layer === layer ? band.count : null;
    if (from == null || target < from || target === from || !visible || gap > 8000) {
      anim = null;
      setBand(layer, target);
      if (endPos && nozzle) nozzle.position.set(...endPos);
      return;
    }
    const running = !!anim;
    anim = { layer, from, to: target, t0: now, dur: Math.min(4000, Math.max(300, gap)), endPos };
    if (!running) requestAnimationFrame(tick);
  }
  const clearRecent = () => showLayerDone(null);

  function setNozzle(pos) {
    if (pathLine) { scene.remove(pathLine); pathLine.geometry.dispose(); pathLine = null; }
    if (!pos || !Number.isFinite(pos.x) || !Number.isFinite(pos.y)) {
      if (nozzle) nozzle.visible = false;
      clearRecent();
      lastFound = null;
      requestRender();
      return null;
    }
    if (!nozzle) {
      nozzle = new THREE.Group();
      const tip = new THREE.Mesh(new THREE.ConeGeometry(2.2, 6, 16), nozzleMat);
      tip.rotation.x = -Math.PI / 2;          // point down (z up)
      tip.position.z = 3;
      nozzle.add(tip);
      nozzle.renderOrder = 10;
      scene.add(nozzle);
    }
    const z = Number.isFinite(pos.z) ? pos.z : (data && cur >= 0 ? data.layerZ[cur] : 0);
    const endPos = [pos.x, pos.y, z];
    if (!anim) nozzle.position.set(...endPos);
    nozzle.visible = true;
    let found = null, kBest = -1, tBest = 0;
    if (data && runStart && cur >= 0) {
      const r0 = data.layerRun[cur], r1 = cur + 1 < data.layerCount ? data.layerRun[cur + 1] : data.runCount;
      let best = Infinity;
      for (let r = r0; r < r1; r++) {
        for (let k = runStart[r]; k + 1 < runStart[r + 1]; k++) {
          const ax = positions[3 * k], ay = positions[3 * k + 1], bx = positions[3 * k + 3], by = positions[3 * k + 4];
          const dx = bx - ax, dy = by - ay, l2 = dx * dx + dy * dy;
          const t = l2 > 0 ? Math.max(0, Math.min(1, ((pos.x - ax) * dx + (pos.y - ay) * dy) / l2)) : 0;
          const d = (ax + t * dx - pos.x) ** 2 + (ay + t * dy - pos.y) ** 2;
          if (d < best) { best = d; found = r; kBest = k; tBest = t; }
        }
      }
      if (found != null && best < 4) {         // within 2 mm: that path is being printed now
        // never backwards within a layer (the nearest wall can jump to a neighbour for a moment)
        if (!lastFound || lastFound.layer !== cur || kBest >= lastFound.k) lastFound = { layer: cur, run: found, k: kBest };
        showLayerDone(cur, lastFound.run, lastFound.k, endPos);
      } else {
        found = null;
        // not on an outer wall right now (infill, travel, the other head): keep what it printed so far
        anim = null;
        nozzle.position.set(...endPos);
        if (lastFound && lastFound.layer === cur) showLayerDone(cur, lastFound.run, lastFound.k);
        else clearRecent();
      }
    }
    requestRender();
    return found == null ? null : { points: runStart[found + 1] - runStart[found] };
  }

  let only = false;   // show just the chosen layer (layer slider "Nur diese Schicht")
  function applyLayer(c) {
    cur = c;
    if (!data) return;
    const total = data.segmentCount;
    const printed = c < 0 ? 0 : (c + 1 < data.layerCount ? data.layerSeg[c + 1] : total);
    if (only && c >= 0) {
      const start = data.layerSeg[c];
      gPrinted.setDrawRange(start * 6, (printed - start) * 6);
      gGhost.setDrawRange(0, 0);
    } else {
      gPrinted.setDrawRange(0, printed * 6);
      const gl = c < 0 ? 0 : (c + 1 < data.layerCount ? c + 1 : data.layerCount);
      const gFrom = ghostBefore[gl], gAll = ghostBefore[data.layerCount];
      gGhost.setDrawRange(gFrom * 2, (gAll - gFrom) * 2);
    }
    requestRender();
  }

  // ----- controls -----
  const pointers = new Map();
  let gesture = null;
  let lastTap = 0;
  let moved = 0;
  const onDown = (e) => {
    canvas.setPointerCapture?.(e.pointerId);
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
    moved = 0;
    gesture = null;
  };
  const twoFinger = () => {
    const [a, b] = [...pointers.values()];
    return { cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2, d: Math.hypot(a.x - b.x, a.y - b.y) };
  };
  const onMove = (e) => {
    const prev = pointers.get(e.pointerId);
    if (!prev) return;
    e.preventDefault();
    if (pointers.size === 1) {
      const dx = e.clientX - prev.x, dy = e.clientY - prev.y;
      moved += Math.abs(dx) + Math.abs(dy);
      view.az -= dx * 0.009;
      view.el = Math.min(89 * DEG, Math.max(-10 * DEG, view.el + dy * 0.009));
      prev.x = e.clientX; prev.y = e.clientY;
      placeCamera();
      return;
    }
    const before = gesture ?? twoFinger();
    prev.x = e.clientX; prev.y = e.clientY;
    const now = twoFinger();
    moved += 10;
    if (before.d > 0 && now.d > 0) view.dist = clampDist(view.dist * (before.d / now.d));
    const perPx = (2 * view.dist * Math.tan((FOV * DEG) / 2)) / Math.max(1, host.clientHeight);
    const right = new THREE.Vector3().setFromMatrixColumn(camera.matrix, 0);
    const up = new THREE.Vector3().setFromMatrixColumn(camera.matrix, 1);
    view.target.addScaledVector(right, -(now.cx - before.cx) * perPx).addScaledVector(up, (now.cy - before.cy) * perPx);
    gesture = now;
    placeCamera();
  };
  const onUp = (e) => {
    pointers.delete(e.pointerId);
    gesture = null;
    if (e.type === 'pointerup' && pointers.size === 0 && moved < 8) {
      const t = performance.now();
      if (t - lastTap < 320) { home(); lastTap = 0; } else lastTap = t;
    }
  };
  const clampDist = (d) => Math.min(view.radius * 12, Math.max(view.radius * 0.15, d));
  const onWheel = (e) => {
    e.preventDefault();
    view.dist = clampDist(view.dist * Math.exp(e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0015)));
    placeCamera();
  };
  canvas.addEventListener('pointerdown', onDown);
  canvas.addEventListener('pointermove', onMove);
  canvas.addEventListener('pointerup', onUp);
  canvas.addEventListener('pointercancel', onUp);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  canvas.addEventListener('dblclick', (e) => { e.preventDefault(); home(); });

  resize();
  home();

  return {
    load,
    get loaded() { return !!data; },
    get layerCount() { return data?.layerCount ?? 0; },
    get layer() { return cur; },
    // {layer (1-based), z, progress} → highlights everything up to the current layer.
    setProgress(state) { const c = layerFor(state); if (c !== cur || !data) applyLayer(c); return c; },
    setOnly(v) { if (only !== !!v) { only = !!v; applyLayer(cur); } },
    // {x, y, z} of the nozzle or null: red marker and the path being printed highlighted in orange
    setNozzle,
    setColors(primary, heads = null) { applyColors(primary, heads); },
    setTheme({ ghost, ghostOpacity, plate, plateOpacity, grid, gridOpacity } = {}) {
      if (ghost) ghostMat.color.set(ghost);
      if (ghostOpacity != null) ghostMat.opacity = ghostOpacity;
      if (plate) plateMat.color.set(plate);
      if (plateOpacity != null) plateMat.opacity = plateOpacity;
      if (grid) gridMat.color.set(grid);
      if (gridOpacity != null) gridMat.opacity = gridOpacity;
      requestRender();
    },
    home,
    render: requestRender,
    dispose() {
      if (disposed) return;
      disposed = true;
      ro.disconnect();
      io.disconnect();
      clearModel();
      for (const o of [...plateGroup.children]) o.geometry.dispose();
      dropBand();
      for (const m of [plateMat, gridMat, printedMat, ghostMat, nozzleMat, pathMat, bandMat]) m.dispose();
      if (nozzle) nozzle.children.forEach((c) => c.geometry.dispose());
      if (pathLine) pathLine.geometry.dispose();
      renderer.dispose();
      renderer.forceContextLoss?.();
      canvas.remove();
    },
  };
}
