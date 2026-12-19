// Live view (DESIGN.md 3.3), full-screen cover: camera (API.md 8), current step, controls, speed panel, details.
// The camera asks for the next picture only after the previous one arrived (at most five per second, FRAME_MS) and only
// while the view is open and the page is visible.

import { h, icon, morph } from '../dom.js';
import * as ui from '../ui.js';
import * as fmt from '../format.js';
import { store, printerById } from '../store.js';
import { controls, busyLine, speedContent, speedLabel } from './detail.js';

const STEPS = ['Vorbereiten', 'Aufheizen', 'Drucken', 'Abschluss', 'Fertig'];
const NO_PICTURE_AFTER = 10_000;
const FRAME_MS = 200;
const FLV_PLAYABLE = (() => {
  try { return document.createElement('video').canPlayType('video/x-flv') !== ''; } catch { return false; }
})();

class Camera {
  constructor(printerId) {
    this.id = printerId;
    this.el = h('div', { class: 'camera', 'data-keep': '' });
    this.img = null;
    this.url = null;
    this.etag = null;
    this.running = false;
    this.startedAt = 0;
    this.failed = false;
    this.mode = null;
    this.onVisible = () => { if (!document.hidden) this.wake?.(); };
  }

  setMode(mode) {
    if (mode === this.mode) return;
    this.mode = mode;
    this.stop();
    this.dropVideo();
    if (mode === 'snapshot') this.start();
    if (mode === 'flv' && FLV_PLAYABLE) this.startVideo();
    this.paint();
  }

  // Kobra S1: the Pi passes the printer's FLV stream through (API.md 8). Only a browser that plays FLV itself gets a
  // <video>; Safari and Chrome do not, they get the hint text instead.
  startVideo() {
    this.videoState = 'starting';
    this.video = h('video', { muted: true, autoplay: true, playsinline: true, 'aria-label': 'Kamerabild' });
    this.video.onplaying = () => { this.videoState = 'playing'; this.paint(); };
    this.video.onerror = () => { this.videoState = 'failed'; this.paint(); };
    this.video.src = `/api/printers/${this.id}/camera.flv`;
  }

  dropVideo() {
    if (!this.video) return;
    this.video.removeAttribute('src');
    this.video.load();
    this.video = null;
    this.videoState = null;
  }

  start() {
    this.running = true;
    this.startedAt = Date.now();
    this.failed = false;
    this.gen = (this.gen || 0) + 1;
    document.addEventListener('visibilitychange', this.onVisible);
    this.loop(this.gen);
  }

  stop() {
    this.running = false;
    this.gen = (this.gen || 0) + 1;
    document.removeEventListener('visibilitychange', this.onVisible);
    this.wake?.();
  }

  dispose() {
    this.stop();
    this.dropVideo();
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = null;
  }

  sleep(ms) {
    return new Promise((resolve) => {
      const t = setTimeout(() => { this.wake = null; resolve(); }, ms);
      this.wake = () => { clearTimeout(t); this.wake = null; resolve(); };
    });
  }

  async loop(gen) {
    while (this.running && gen === this.gen) {
      if (document.hidden) { await this.sleep(60_000); continue; }
      const t0 = Date.now();
      try {
        const res = await fetch(`/api/printers/${this.id}/camera.jpg`, {
          headers: this.etag ? { 'If-None-Match': this.etag } : {}, cache: 'no-store', credentials: 'same-origin',
        });
        if (!this.running || gen !== this.gen) break;
        if (res.status === 200) {
          const blob = await res.blob();
          this.etag = res.headers.get('ETag');
          this.show(blob);
          this.failed = false;
        } else if (res.status !== 304 && res.status !== 204) {
          this.failed = true;
        }
      } catch {
        this.failed = true;
      }
      this.paint();
      const wait = Math.max(0, FRAME_MS - (Date.now() - t0)) + (this.failed ? 2000 : 0);
      await this.sleep(wait);
    }
  }

  show(blob) {
    const url = URL.createObjectURL(blob);
    const old = this.url;
    this.url = url;
    if (!this.img) {
      this.img = h('img', { alt: 'Kamerabild' });
      this.img.decoding = 'async';
    }
    this.img.onload = () => { if (old) URL.revokeObjectURL(old); };
    this.img.onerror = () => { if (old) URL.revokeObjectURL(old); };
    this.img.src = url;
  }

  paint() {
    let key;
    if (this.mode === 'snapshot') {
      if (this.img && this.url) key = 'img';
      else if (!this.failed && Date.now() - this.startedAt < NO_PICTURE_AFTER) key = 'wait';
      else key = 'Kein Kamerabild';
    } else if (this.mode === 'flv') {
      if (!FLV_PLAYABLE) key = 'Die Kobra-Kamera lässt sich in diesem Browser nicht abspielen.';
      else if (this.videoState === 'failed') key = 'Die Kamera liefert kein Bild. Läuft der Drucker und ist er erreichbar?';
      else key = this.videoState === 'playing' ? 'video' : 'video-wait';
    } else if (this.mode === 'needsCode') key = 'Für die Kamera den Zugangscode eintragen.';
    else key = 'Kein Kamerabild';
    if (key === this.key) return;
    this.key = key;
    this.el.classList.toggle('black', key !== 'img' && key !== 'wait');
    if (key === 'img') this.el.replaceChildren(this.img);
    else if (key === 'wait') this.el.replaceChildren(ui.spinnerIcon());
    else if (key === 'video') this.el.replaceChildren(this.video);
    else if (key === 'video-wait') this.el.replaceChildren(this.video, ui.spinner('Kamera startet …'));
    else if (this.mode === 'flv' && FLV_PLAYABLE) {
      this.el.replaceChildren(icon('video-slash'), h('span', { class: 't-subheadline' }, key),
        ui.button('Erneut versuchen', { tone: 'light', onClick: () => { this.dropVideo(); this.startVideo(); this.paint(); } }));
    } else this.el.replaceChildren(icon('video-slash'), h('span', { class: 't-subheadline' }, key));
    const printer = printerById(this.id);
    if (printer) this.el.setAttribute('aria-label', `Kamera ${printer.name}`);
  }
}

function cameraMode(printer, st) {
  const cam = st?.capabilities?.camera;
  if (printer.kind === 'bambuLAN' && !printer.hasSecret) return 'needsCode';
  if (cam === 'snapshot' || cam === 'flv') return cam;
  return 'none';
}

function stepPanel(s) {
  const idx = s.phase?.stepIndex;
  return ui.panel('Aktueller Schritt', 'steps',
    h('div', { class: 'chips' }, STEPS.map((name, i) => h('span', {
      class: ['chip', idx === i && 'active', idx != null && i < idx && 'reached'],
    }, name))),
    h('div', { class: 't-title3' }, s.phase?.title ?? s.stateText),
    s.phase?.detail && h('div', { class: 't-subheadline secondary num' }, s.phase.detail),
    s.isActive && ui.bar(s.progress, ui.toneFor(s.state)));
}

function detailsPanel(s) {
  const cells = [];
  if (s.fileName) cells.push(ui.metric('doc', 'Datei', s.fileName));
  if (s.totalLayers > 0) cells.push(ui.metric('layers', 'Schicht', `${s.currentLayer ?? 0} / ${s.totalLayers}`));
  if (s.remainingSeconds != null) {
    cells.push(ui.metric('clock', 'Restzeit', fmt.duration(s.remainingSeconds)));
    cells.push(ui.metric('flag', 'Fertig um', fmt.finishAt(s.remainingSeconds)));
  }
  if (s.printDuration > 0) cells.push(ui.metric('hourglass', 'Gedruckt seit', fmt.duration(s.printDuration)));
  // Every head that heats or is hot (several on the U1), the active one marked – not always head 1.
  const tools = s.tools ?? [];
  tools.forEach((t, i) => {
    if (tools.length > 1 && !(t.target > 0) && t.temperature < 50 && i !== s.activeTool) return;
    const name = tools.length > 1 ? `Düse T${i + 1}${i === s.activeTool ? ' (aktiv)' : ''}` : 'Düse';
    cells.push(ui.metric('flame', name, fmt.tempPair(t)));
  });
  if (s.bed) cells.push(ui.metric('square-fill', 'Bett', fmt.tempPair(s.bed)));
  if (s.fanPercent != null) cells.push(ui.metric('fan', 'Lüfter', `${Math.trunc(s.fanPercent)} %`));
  const sl = speedLabel(s);
  if (sl) cells.push(ui.metric('speedometer', 'Tempo', sl));
  const slot = s.activeTool ?? s.filamentBox?.activeSlot;
  const f = slot != null ? s.filaments?.[slot] : null;
  if (f?.present) cells.push(ui.metric('hexgrid', 'Filament', `${slot + 1}: ${f.type || '?'}`));
  return ui.panel('Details', 'gauge', h('div', { class: 'grid3 loose' }, cells));
}

function liveContent(printer) {
  const st = store.states[printer.id];
  const s = st?.status;
  if (!st || !s) {
    if (st?.error) return h('div', { class: 'stack' }, ui.panel('Nicht erreichbar', 'wifi-excl', h('p', { class: 't-callout secondary' }, st.error)));
    return ui.spinner('Verbinde …', 'pad');
  }
  const speed = speedContent(printer, st);
  const ctl = s.isActive ? controls(printer, st) : null;
  return h('div', { class: 'stack' },
    stepPanel(s),
    ctl && h('div', { class: 'stack' }, ctl, busyLine(printer)),
    speed && ui.panel('Tempo', 'speedometer', speed),
    detailsPanel(s));
}

export function openLive(printerId, { onClose }) {
  const cover = ui.presentCover({ label: 'Live', onDismiss: onClose });
  cover.setNav(ui.navBar({ title: 'Live', left: ui.navText('Fertig', onClose) }));
  const camera = new Camera(printerId);
  const rest = h('div');
  cover.body.append(h('div', { class: 'stack' }, camera.el, rest));
  let restNode = rest;
  const update = () => {
    const printer = printerById(printerId);
    if (!printer) { onClose(); return; }
    camera.setMode(cameraMode(printer, store.states[printerId]));
    camera.paint();
    restNode = morph(restNode, h('div', null, liveContent(printer)));
  };
  update();
  return {
    key: `live:${printerId}`,
    update,
    close() { camera.dispose(); cover.close(); },
  };
}
