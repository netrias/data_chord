/** Load and preview permissible values for one segmentation dialog. */

import { escapeHtml } from '/assets/shared/html.js';

const PREVIEW_DELAY_MS = 120;

export const createSegmentPvPreview = (loadPvs, labelOf) => {
  const requests = new Map();
  const values = new Map();
  const failed = new Set();
  let timer;

  // Keep a failed request for this dialog so hovering cannot trigger a retry loop.
  const load = (cdeKey) => {
    if (!requests.has(cdeKey)) {
      const request = loadPvs(cdeKey)
        .catch(() => {
          failed.add(cdeKey);
          return [];
        })
        .then((pvs) => {
          const available = pvs ?? [];
          values.set(cdeKey, available);
          return available;
        });
      requests.set(cdeKey, request);
    }
    return requests.get(cdeKey);
  };

  const loaded = (cdeKey) => values.get(cdeKey);
  const cancel = () => clearTimeout(timer);

  const render = (preview, cdeKey, onLoaded) => {
    cancel();
    if (!cdeKey) {
      preview.replaceChildren();
      return;
    }

    const pvs = loaded(cdeKey);
    let rows = '<div class="seg-pv-none">Loading…</div>';
    if (failed.has(cdeKey)) rows = '<div class="seg-pv-none">The permissible values did not load.</div>';
    else if (pvs) rows = pvs.map((pv) => `<div class="seg-pv-row">${escapeHtml(pv)}</div>`).join('');
    preview.innerHTML = `
      <h3 class="seg-cb-title">${escapeHtml(labelOf(cdeKey))}</h3>
      <div class="seg-pv-sec">Permissible values</div>
      <div class="seg-cb-pvs">${rows}</div>
    `;
    if (pvs) return;
    timer = setTimeout(() => { void load(cdeKey).then(onLoaded); }, PREVIEW_DELAY_MS);
  };

  return { load, loaded, render, cancel };
};
