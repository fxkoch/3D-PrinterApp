// „Stromgünstig – fertig bis ca. …“ (API.md 24.1): the logic shared by the start dialog (actions.js) and by
// „Hochladen und drucken“ (send.js). No DOM and no imports – the callers hand in what to ask and what to show, so the
// tests run this file in node (test_power_round2.CheapStartJsTests).

// The live preview while the dialog is open: every change asks again, only the newest answer counts.
// ask(finishBy) → the answer of POST …/startPlan/preview; view: {busy(on), line(text), shown(preview | null)}.
export function cheapPreview({ time, ask, view }) {
  const st = { on: false, time, plan: null, seq: 0 };
  const update = async () => {
    const seq = ++st.seq;
    st.plan = null;
    view.shown(null);
    if (!st.on) {
      // switched off – also while a preview is on its way: its answer no longer counts, so „Drucken“ is free again
      view.line('');
      view.busy(false);
      return;
    }
    view.line('Wird berechnet …');
    view.busy(true);
    try {
      const p = await ask(st.time);
      if (seq !== st.seq) return;
      st.plan = p;
      view.line(p.text);
      view.shown(p);
    } catch (err) {
      if (seq === st.seq) view.line(err.message);
    } finally {
      if (seq === st.seq) view.busy(false);
    }
  };
  return {
    state: st,
    setOn(on) { st.on = !!on; return update(); },
    setTime(t) { if (!t) return null; st.time = t; return st.on ? update() : null; },
  };
}

// The plan command. expectAt is the start the dialog showed (null: „startet sofort“): the hub plans only that start
// (± 60 s) and answers 409 plan_changed otherwise – it never starts or plans something the user did not see.
export function planBody({ path, finishBy, plan, headMap }) {
  return {
    command: 'plan', kind: 'start', path, finishBy, confirm: true,
    expectAt: plan?.mode === 'plan' ? plan.at : null, ...(headMap ? { headMap } : {}),
  };
}

// „… – startet sofort, fertig ca. 18:10“ → „…“: after an upload nothing starts by itself.
export const notPlannedText = (p) =>
  `Nicht eingeplant: ${String(p?.text || 'keine Vorschau').replace(/\s*–\s*startet sofort.*$/, '')}. Die Datei liegt auf dem Drucker – zum Drucken unter „Druckdateien“ auf „Drucken“ tippen.`;

// After „Hochladen und einplanen“ (send.js): the file is on the printer now, so the hub knows its estimate (Moonraker
// may need a moment for the metadata: asked again while the reason is "estimate"). A plan is made for exactly the start
// that preview found (expectAt). Never a start right away: without a saving (mode "now") nothing is planned and the
// file stays on the printer. send(body) → truthy when the plan was made (it shows its own error otherwise).
// → {planned: true, preview} | {planned: false, text} (text null: send already showed why).
export async function planAfterUpload({ path, finishBy, headMap, ask, send, tries = 4, wait = (ms) => new Promise((r) => setTimeout(r, ms)) }) {
  let p = null;
  for (let i = 0; i < tries; i += 1) {
    p = await ask(path, finishBy);
    if (p?.reason !== 'estimate') break;
    if (i < tries - 1) await wait(1500);
  }
  if (p?.mode !== 'plan') return { planned: false, text: notPlannedText(p) };
  const ok = await send(planBody({ path, finishBy, plan: p, headMap }));
  return ok ? { planned: true, preview: p } : { planned: false, text: null };
}
