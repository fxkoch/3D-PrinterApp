// Reads a sliced 3MF in the browser without loading it whole (API.md 7.1): the central directory via Blob.slice, the small
// metadata files (slice_info.config, project_settings.config, plate_<n>.png) and the plate G-code as a stream through
// DecompressionStream("deflate-raw"). Also: the printer model line of a G-code file (head 400 000 + tail 60 000 bytes).

const SIG_LOCAL = 0x04034b50;
const SIG_CD = 0x02014b50;
const SIG_EOCD = 0x06054b50;
const SIG_Z64_LOCATOR = 0x07064b50;
const SIG_Z64_EOCD = 0x06064b50;
const MAX_DIRECTORY = 16 * 1024 * 1024;

async function bytes(file, start, end) {
  return new Uint8Array(await file.slice(start, end).arrayBuffer());
}

export const canInflate = (() => {
  try { new DecompressionStream('deflate-raw'); return true; } catch { return false; }
})();

export const canGzip = (() => {
  try { new CompressionStream('gzip'); return true; } catch { return false; }
})();

export async function listEntries(file) {
  const tailLen = Math.min(file.size, 22 + 0xFFFF + 20);
  const tail = await bytes(file, file.size - tailLen, file.size);
  const dv = new DataView(tail.buffer);
  let p = -1;
  for (let i = tail.length - 22; i >= 0; i--) if (dv.getUint32(i, true) === SIG_EOCD) { p = i; break; }
  if (p < 0) throw new Error('Keine ZIP-Datei.');
  let count = dv.getUint16(p + 10, true);
  let cdSize = dv.getUint32(p + 12, true);
  let cdOffset = dv.getUint32(p + 16, true);
  if (count === 0xFFFF || cdSize === 0xFFFFFFFF || cdOffset === 0xFFFFFFFF) {
    const lp = p - 20;
    if (lp < 0 || dv.getUint32(lp, true) !== SIG_Z64_LOCATOR) throw new Error('ZIP64-Verzeichnis fehlt.');
    const at = Number(dv.getBigUint64(lp + 8, true));
    const z = new DataView((await bytes(file, at, at + 56)).buffer);
    if (z.getUint32(0, true) !== SIG_Z64_EOCD) throw new Error('ZIP64-Verzeichnis beschädigt.');
    count = Number(z.getBigUint64(32, true));
    cdSize = Number(z.getBigUint64(40, true));
    cdOffset = Number(z.getBigUint64(48, true));
  }
  if (cdSize > MAX_DIRECTORY || cdOffset + cdSize > file.size) throw new Error('ZIP-Verzeichnis ungültig.');
  const cd = await bytes(file, cdOffset, cdOffset + cdSize);
  const c = new DataView(cd.buffer);
  const utf8 = new TextDecoder();
  const entries = new Map();
  let q = 0;
  for (let n = 0; n < count && q + 46 <= cd.length; n++) {
    if (c.getUint32(q, true) !== SIG_CD) break;
    const flags = c.getUint16(q + 8, true);
    const method = c.getUint16(q + 10, true);
    let compSize = c.getUint32(q + 20, true);
    let size = c.getUint32(q + 24, true);
    const nameLen = c.getUint16(q + 28, true);
    const extraLen = c.getUint16(q + 30, true);
    const commentLen = c.getUint16(q + 32, true);
    let offset = c.getUint32(q + 42, true);
    const name = utf8.decode(cd.subarray(q + 46, q + 46 + nameLen));
    let e = q + 46 + nameLen;
    const end = e + extraLen;
    while (e + 4 <= end) {
      const id = c.getUint16(e, true);
      const len = c.getUint16(e + 2, true);
      if (id === 1) {
        let r = e + 4;
        if (size === 0xFFFFFFFF) { size = Number(c.getBigUint64(r, true)); r += 8; }
        if (compSize === 0xFFFFFFFF) { compSize = Number(c.getBigUint64(r, true)); r += 8; }
        if (offset === 0xFFFFFFFF) { offset = Number(c.getBigUint64(r, true)); }
      }
      e += 4 + len;
    }
    entries.set(name, { name, method, compSize, size, offset, encrypted: (flags & 1) === 1 });
    q = end + commentLen;
  }
  return entries;
}

export const canStream = (entry) => !entry.encrypted && (entry.method === 0 || (entry.method === 8 && canInflate));

export async function entryStream(file, entry) {
  if (!canStream(entry)) throw new Error('Packart wird nicht unterstützt.');
  const lh = new DataView((await bytes(file, entry.offset, entry.offset + 30)).buffer);
  if (lh.getUint32(0, true) !== SIG_LOCAL) throw new Error('ZIP-Eintrag beschädigt.');
  const start = entry.offset + 30 + lh.getUint16(26, true) + lh.getUint16(28, true);
  const raw = file.slice(start, start + entry.compSize).stream();
  return entry.method === 0 ? raw : raw.pipeThrough(new DecompressionStream('deflate-raw'));
}

export async function entryBytes(file, entry, max) {
  if (entry.size > max) throw new Error('Eintrag zu groß.');
  return new Uint8Array(await new Response(await entryStream(file, entry)).arrayBuffer());
}

async function entryText(file, entries, name, max) {
  const e = entries.get(name);
  if (!e || !canStream(e)) return null;
  return new TextDecoder().decode(await entryBytes(file, e, max));
}

// Plates of a sliced 3MF: [{index, hasGcode, seconds, filaments, printerModel, modelId, entry, thumbEntry, problem}]
export async function read3mf(file) {
  const entries = await listEntries(file);
  const plates = new Map();
  const plate = (i) => {
    if (!plates.has(i)) plates.set(i, { index: i, hasGcode: false, seconds: null, filaments: [], printerModel: null, modelId: null, entry: null, thumbEntry: null, problem: null });
    return plates.get(i);
  };
  for (const [name, e] of entries) {
    const m = name.match(/^Metadata\/plate_(\d+)\.gcode$/);
    if (m) Object.assign(plate(Number(m[1])), { hasGcode: true, entry: e });
  }
  try {
    const xml = await entryText(file, entries, 'Metadata/slice_info.config', 4 * 1024 * 1024);
    if (xml) {
      const doc = new DOMParser().parseFromString(xml, 'application/xml');
      for (const el of doc.querySelectorAll('plate')) {
        const meta = (k) => el.querySelector(`:scope > metadata[key="${k}"]`)?.getAttribute('value') ?? null;
        const index = Number(meta('index'));
        if (!Number.isInteger(index) || index < 1) continue;
        const p = plate(index);
        const secs = Number(meta('prediction'));
        p.seconds = Number.isFinite(secs) && secs > 0 ? secs : null;
        p.modelId = meta('printer_model_id') || null;
        p.filaments = [...new Set([...el.querySelectorAll(':scope > filament')].map((f) => f.getAttribute('type')).filter(Boolean))];
      }
    }
  } catch { /* metadata is optional */ }
  let model = null;
  try {
    const json = await entryText(file, entries, 'Metadata/project_settings.config', 8 * 1024 * 1024);
    if (json) model = (JSON.parse(json).printer_model || '').trim() || null;
  } catch { /* optional */ }
  for (const p of plates.values()) {
    p.printerModel = model;
    p.thumbEntry = entries.get(`Metadata/plate_${p.index}.png`) || entries.get(`Metadata/plate_${p.index}_small.png`) || null;
  }
  return [...plates.values()].sort((a, b) => a.index - b.index);
}

export async function thumbnailUrl(file, entry) {
  const data = await entryBytes(file, entry, 2 * 1024 * 1024);
  return URL.createObjectURL(new Blob([data], { type: 'image/png' }));
}

// G-code: printer model from "; printer_model = …" in the first 400 000 / last 60 000 bytes (like BambuPackage.info).
export async function gcodeInfo(file) {
  const headBytes = await bytes(file, 0, Math.min(file.size, 400_000));
  const isZip = headBytes.length >= 4 && headBytes[0] === 0x50 && headBytes[1] === 0x4B && headBytes[2] === 3 && headBytes[3] === 4;
  if (isZip) return { isZip: true, printerModel: null };
  const dec = new TextDecoder();
  let text = dec.decode(headBytes);
  if (file.size > 400_000) text += '\n' + dec.decode(await bytes(file, Math.max(400_000, file.size - 60_000), file.size));
  for (const line of text.split('\n')) {
    if (line.startsWith('; printer_model = ')) {
      const v = line.slice(18).trim();
      if (v) return { isZip: false, printerModel: v };
    }
  }
  return { isZip: false, printerModel: null };
}
