/**
 * Stage 2 segmentation dialog: split one column's values into 2 to 6 parts.
 *
 * The sentence at the top is the control: "Split values like ‹value› into
 * [A] and [B] + another". The area below shows one thing at a time: the
 * example animation, the CDE list for an open slot, or the check results.
 *
 * This module owns rendering and events. The draft's rules live in
 * `segment_draft.js`. The caller supplies the column's values, the PV CDEs, and
 * functions that load PVs and run the check, and it receives the finished
 * segmentation through `onApply`.
 */
import { escapeHtml } from '/assets/shared/html.js';
import { prepareSearchCandidate, scoreSearch } from '/assets/shared/fuzzy-search.js';
import {
  LETTERS,
  MAX_PARTS,
  MIN_PARTS,
  VALUE_FIELD,
  addedRowId,
  allFilled,
  applyBlockedReason,
  checkBody,
  correctionIsExample,
  exampleParts,
  examples,
  freeValues,
  hasResults,
  isStale,
  newDraft,
  resultPart,
  resultRowId,
  specParts,
  withAddedRow,
  withAnotherSlot,
  withCell,
  withResults,
  withSlot,
  withValue,
  withoutAddedRow,
  withoutSlot,
} from './segment_draft.js';

const SAMPLE_COUNT = 3;
const PICK_CLOSE_MS = 250;
const EXAMPLE_LEAVE_MS = 350;
const PV_PEEK_DELAY_MS = 120;
const MAX_LIST_OPTIONS = 100;
const CHECK_FAILED = 'The check did not finish. Please try again.';

const PHASE = { IDLE: 'idle', LEAVING: 'leaving', CHECKING: 'checking', DONE: 'done' };

export const SPLIT_ICON_SVG = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1.5 8h5"/><path d="M6.5 8l4.5-4h3"/><path d="M6.5 8l4.5 4h3"/><path d="M12.5 2.5l1.5 1.5-1.5 1.5"/><path d="M12.5 10.5l1.5 1.5-1.5 1.5"/></svg>';
const CLOSE_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg>';

/** The split story, large in the dialog intro and small in the Segment tooltip. */
export const splitDemoHtml = (size) => `
  <div class="seg-dm seg-dm--${size}" aria-hidden="true">
    <div class="seg-dm-src"><span class="seg-dm-p seg-dm-l">5 mg<span class="seg-dm-comma">,</span></span><span class="seg-dm-p seg-dm-r">twice daily</span></div>
    <div class="seg-dm-arrow">↓</div>
    <div class="seg-dm-cols">
      <div class="seg-dm-col seg-lc--a"><div class="seg-dm-th"><span class="seg-lt seg-lt--a">A</span><span>Dose Unit</span></div><div class="seg-dm-slot"><span class="seg-dm-fin">mg</span></div></div>
      <div class="seg-dm-col seg-lc--b"><div class="seg-dm-th"><span class="seg-lt seg-lt--b">B</span><span>Dose Frequency</span></div><div class="seg-dm-slot"><span class="seg-dm-fin">Twice daily</span></div></div>
    </div>
  </div>
`;

const _esc = (value) => escapeHtml(String(value ?? ''));
const _letterClass = (index) => LETTERS[index].toLowerCase();
const _plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;
const _sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

const _rank = (query, items, fieldsOf) => items
  .map((item, index) => ({ item, index, score: scoreSearch(query, prepareSearchCandidate(fieldsOf(item))) }))
  .filter(({ score }) => score !== null)
  .sort((left, right) => left.score - right.score || left.index - right.index)
  .map(({ item }) => item);

const _prefersReducedMotion = () => Boolean(
  globalThis.window?.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches,
);

let _dialogCount = 0;

/**
 * Move or use the active option of a combobox's listbox (ArrowUp, ArrowDown, Enter).
 * Returns true when the key was handled.
 */
const _listboxKey = (input, list, key) => {
  if (!list) return false;
  const options = [...list.querySelectorAll('[role="option"]')];
  if (!options.length) return false;
  const current = options.findIndex((option) => option.id === input.getAttribute('aria-activedescendant'));
  if (key === 'Enter') {
    if (current < 0) return false;
    /** @type {HTMLElement} */ (options[current]).click();
    return true;
  }
  const step = { ArrowDown: 1, ArrowUp: -1 }[key];
  if (!step) return false;
  const next = options[Math.max(0, Math.min(options.length - 1, current + step))];
  options.forEach((option) => option.classList.toggle('is-active', option === next));
  input.setAttribute('aria-activedescendant', next.id);
  next.scrollIntoView?.({ block: 'nearest' });
  return true;
};

/**
 * Open the dialog for one column.
 * @param {Object} options
 * @param {{key: string, label: string}} options.column
 * @param {string[]} options.values - The column's distinct values
 * @param {Array<{key: string, label: string, description: string}>} options.cdes - PV CDEs only
 * @param {string[]} [options.aiKeys] - AI-suggested CDE keys for the column, best first
 * @param {{spec: {parts: Array, examples: Array}, preferredValue: string|null}|null} [options.existing]
 * @param {function(string): Promise<string[]>} options.loadPvs
 * @param {function(Object): Promise<{samples: Array}>} options.runCheck
 * @param {function({spec: Object, preferredValue: string}): void} options.onApply
 * @param {function(): void} [options.onRemove]
 * @param {function(): void} [options.onClose]
 * @param {boolean} [options.reducedMotion] - Defaults to the user's prefers-reduced-motion setting
 * @returns {{element: HTMLElement, close: function(): void}}
 */
export const openSegmentDialog = (options) => {
  const { column, values, cdes, existing = null, loadPvs, runCheck, onApply, onRemove, onClose } = options;
  const aiKeys = options.aiKeys ?? [];
  const reducedMotion = options.reducedMotion ?? _prefersReducedMotion();
  const cdeByKey = new Map(cdes.map((cde) => [cde.key, cde]));
  const checkCount = Math.min(SAMPLE_COUNT, values.length);
  const idPrefix = `seg${(_dialogCount += 1)}`;
  const labelOf = (key) => cdeByKey.get(key)?.label ?? key;

  let draft = newDraft(existing, values);
  const ui = {
    phase: PHASE.IDLE,
    error: '',
    fixing: false,
    openSlot: null,
    peek: null,
    query: '',
    valueOpen: false,
    valueQuery: '',
    activeCell: null,
    // Results fade in once, when they arrive; later renders of the same results do not repeat it.
    resultsArrived: false,
  };
  const pvsByCde = new Map();
  const pvLoadFailed = new Set();
  let pickTimer = null;
  let peekTimer = null;
  let closed = false;

  // A native modal dialog keeps focus inside and makes the page inert.
  const root = document.createElement('dialog');
  root.className = 'seg-dialog';
  root.setAttribute('aria-labelledby', `${idPrefix}-title`);
  root.innerHTML = `
    <div class="seg-top">
      <h2 class="seg-title" id="${idPrefix}-title"><span class="seg-title-ico">${SPLIT_ICON_SVG}</span><span><span class="sr-only">Split </span><span class="seg-colname">${_esc(column.label)}</span></span></h2>
      <button type="button" class="seg-icon-btn" data-seg="close" aria-label="Close">${CLOSE_ICON}</button>
    </div>
    <div class="seg-sent" role="group" aria-label="What to split the value into"></div>
    <div class="seg-area"></div>
    <div class="seg-foot"></div>
  `;
  const sentEl = root.querySelector('.seg-sent');
  const areaEl = root.querySelector('.seg-area');
  const footEl = root.querySelector('.seg-foot');

  /* ─── PVs: one cache per dialog ───────────────────────── */
  // A failed load is kept as an empty list, so the dialog does not retry in a loop; reopening it retries.
  const ensurePvs = (cdeKey) => {
    if (pvsByCde.has(cdeKey)) return Promise.resolve(pvsByCde.get(cdeKey));
    const pending = loadPvs(cdeKey).catch(() => {
      pvLoadFailed.add(cdeKey);
      return [];
    }).then((pvs) => {
      pvsByCde.set(cdeKey, pvs ?? []);
      return pvsByCde.get(cdeKey);
    });
    pvsByCde.set(cdeKey, pending);
    return pending;
  };
  const loadedPvs = (cdeKey) => {
    const pvs = pvsByCde.get(cdeKey);
    return Array.isArray(pvs) ? pvs : null;
  };

  /* ─── Sentence ────────────────────────────────────────── */
  const slotHtml = (cdeKey, index) => {
    const letter = LETTERS[index];
    const open = ui.openSlot === index;
    const count = draft.slots.length;
    const join = index < count - 2 ? ',' : (index === count - 2 ? 'and' : '');
    const classes = ['seg-slot', `seg-sl--${_letterClass(index)}`, cdeKey ? 'is-filled' : '', open ? 'is-open' : '']
      .filter(Boolean).join(' ');
    const name = cdeKey
      ? `<span class="seg-slot-name">${_esc(labelOf(cdeKey))}</span>`
      : '<span class="seg-slot-ph">pick a CDE</span>';
    const remove = count > MIN_PARTS
      ? `<button type="button" class="seg-slot-x" data-seg="remove-slot" data-index="${index}" aria-label="Remove part ${letter}">${CLOSE_ICON}</button>`
      : '';
    return `
      <span class="seg-slot-wrap">
        <button type="button" class="${classes}" data-seg="toggle-slot" data-index="${index}" aria-expanded="${open}" aria-label="Part ${letter}: ${_esc(cdeKey ? labelOf(cdeKey) : 'no CDE chosen')}">
          <span class="seg-lt seg-lt--${_letterClass(index)}" aria-hidden="true">${letter}</span>${name}<span class="seg-caret" aria-hidden="true">▾</span>
        </button>${remove}${join ? `<span class="seg-sw">${join}</span>` : ''}
      </span>
    `;
  };

  const checkTitle = () => {
    if (!allFilled(draft)) return 'Pick a CDE for each slot';
    return checkCount ? '' : 'This column has no values to check';
  };

  const renderSentence = () => {
    const busy = ui.phase === PHASE.CHECKING || ui.phase === PHASE.LEAVING;
    const title = checkTitle();
    const label = hasResults(draft) ? 'Check again' : `Check ${_plural(checkCount, 'value')}`;
    const chip = values.length
      ? `<button type="button" class="seg-vchip" data-seg="toggle-value" aria-haspopup="listbox" aria-expanded="${ui.valueOpen}" aria-label="Example value ${_esc(draft.value)}. Change it."><span class="seg-vchip-text">“${_esc(draft.value)}”</span><span class="seg-caret" aria-hidden="true">▾</span></button>`
      : '<button type="button" class="seg-vchip" disabled><span class="seg-vchip-text">no values</span></button>';
    sentEl.innerHTML = `
      <span class="seg-sw">Split values like</span>
      <span class="seg-vwrap${ui.valueOpen ? ' is-open' : ''}">${chip}${ui.valueOpen ? valuePopoverHtml() : ''}</span>
      <span class="seg-sw">into</span>
      ${draft.slots.map(slotHtml).join('')}
      ${draft.slots.length < MAX_PARTS ? '<button type="button" class="seg-another" data-seg="add-slot">+ another</button>' : ''}
      <span class="seg-sent-act">
        ${isStale(draft) ? '<span class="seg-stale">CDEs changed</span>' : ''}
        <button type="button" class="seg-btn-check" data-seg="check" ${title || busy ? 'disabled' : ''} ${title ? `title="${_esc(title)}"` : ''}>${label}</button>
      </span>
    `;
    if (ui.valueOpen) renderValueOptions();
  };

  const valuePopoverHtml = () => `
    <div class="seg-vpop">
      <div class="dd-search"><input type="search" class="seg-value-search" role="combobox" aria-expanded="true" aria-controls="${idPrefix}-values" aria-autocomplete="list" placeholder="Search…" aria-label="Search values in this column" autocomplete="off" value="${_esc(ui.valueQuery)}" /></div>
      <div class="seg-pv-sec">${_esc(`${values.length} distinct`)}</div>
      <div class="seg-vpop-list" id="${idPrefix}-values" role="listbox" aria-label="Values in ${_esc(column.label)}"></div>
    </div>
  `;

  const renderValueOptions = () => {
    const list = sentEl.querySelector('.seg-vpop-list');
    if (!list) return;
    sentEl.querySelector('.seg-value-search')?.removeAttribute('aria-activedescendant');
    const ranked = _rank(ui.valueQuery, values, (value) => [value]).slice(0, MAX_LIST_OPTIONS);
    list.innerHTML = ranked.length
      ? ranked.map((value, index) => `<button type="button" tabindex="-1" id="${idPrefix}-v${index}" class="seg-pv-opt seg-pv-opt--raw${value === draft.value ? ' is-current' : ''}" role="option" aria-selected="${value === draft.value}" data-seg="pick-value" data-value="${_esc(value)}">${_esc(value)}</button>`).join('')
      : '<div class="seg-pv-none">No match</div>';
  };

  /* ─── Area: intro ─────────────────────────────────────── */
  const introHtml = (leaving) => `
    <div class="seg-intro">
      <div class="seg-frame${leaving ? ' is-leaving' : ''}" role="img" aria-label="Example, not your data: 5 mg, twice daily splits into Dose Unit, mg, and Dose Frequency, Twice daily">
        <div class="seg-frame-h"><span class="seg-frame-title">Example</span><span class="seg-frame-sub">not your data</span></div>
        ${splitDemoHtml('big')}
      </div>
    </div>
  `;

  /* ─── Area: CDE list for an open slot ─────────────────── */
  const browserOrder = () => {
    const index = ui.openSlot;
    const usable = (key) => !draft.slots.includes(key) || draft.slots[index] === key;
    const rank = (list) => _rank(ui.query, list.filter((cde) => usable(cde.key)), (cde) => [cde.label, cde.key, cde.description]);
    const aiSet = new Set(aiKeys);
    const ai = rank(aiKeys.map((key) => cdeByKey.get(key)).filter(Boolean));
    const rest = rank(cdes.filter((cde) => !aiSet.has(cde.key)));
    return { ai, rest, all: [...ai, ...rest] };
  };

  const peekKey = (order) => {
    const keys = order.all.map((cde) => cde.key);
    if (keys.includes(ui.peek)) return ui.peek;
    if (keys.includes(draft.slots[ui.openSlot])) return draft.slots[ui.openSlot];
    return keys[0] ?? null;
  };

  const browseHtml = () => {
    const index = ui.openSlot;
    return `
      <div class="seg-cb" role="group" aria-label="Common data element for part ${LETTERS[index]}">
        <div class="seg-cb-list">
          <div class="seg-cb-head"><span class="seg-lt seg-lt--${_letterClass(index)}" aria-hidden="true">${LETTERS[index]}</span><div class="dd-search"><input type="search" class="seg-cde-search" role="combobox" aria-expanded="true" aria-controls="${idPrefix}-cdes" aria-autocomplete="list" placeholder="Search…" aria-label="Search common data elements" autocomplete="off" value="${_esc(ui.query)}" /></div></div>
          <div class="dd-list seg-cde-list" id="${idPrefix}-cdes" role="listbox" aria-label="Common data elements with permissible values"></div>
        </div>
        <div class="seg-cb-prev"></div>
      </div>
    `;
  };

  const renderCdeList = () => {
    const list = areaEl.querySelector('.seg-cde-list');
    if (!list) return;
    const order = browserOrder();
    const peek = peekKey(order);
    const index = ui.openSlot;
    const optionIds = new Map(order.all.map((cde, position) => [cde.key, `${idPrefix}-cde${position}`]));
    const option = (cde, kind) => {
      const selected = draft.slots[index] === cde.key;
      const classes = ['dd-opt', kind, selected ? `is-sel seg-lc--${_letterClass(index)}` : '', !selected && cde.key === peek ? 'is-peek' : '']
        .filter(Boolean).join(' ');
      return `<button type="button" tabindex="-1" id="${optionIds.get(cde.key)}" class="${classes}" role="option" aria-selected="${selected}" data-seg="pick-cde" data-cde="${_esc(cde.key)}"><span class="dd-row"><span class="name">${_esc(cde.label)}</span>${selected ? '<span class="seg-dd-check" aria-hidden="true">✓</span>' : ''}</span>${cde.description ? `<span class="dd-desc">${_esc(cde.description)}</span>` : ''}</button>`;
    };
    const section = (label, options, kind) => (options.length
      ? `<section class="dd-section"><div class="dd-section-label">${_esc(label)}</div>${options.map((cde) => option(cde, kind)).join('')}</section>`
      : '');
    list.innerHTML = order.all.length
      ? section('AI suggestions', order.ai, 'ai') + section('Common data elements with permissible values', order.rest, 'alt')
      : '<div class="dd-empty">No match</div>';
    markActiveCde(peek);
    renderPvPreview(peek);
  };

  /** The search box points at the previewed CDE, so a screen reader announces it as the arrows move. */
  const markActiveCde = (cdeKey) => {
    const search = areaEl.querySelector('.seg-cde-search');
    const option = cdeKey ? areaEl.querySelector(`[data-seg="pick-cde"][data-cde="${CSS.escape(cdeKey)}"]`) : null;
    if (option) search?.setAttribute('aria-activedescendant', option.id);
    else search?.removeAttribute('aria-activedescendant');
  };

  const renderPvPreview = (cdeKey) => {
    const preview = areaEl.querySelector('.seg-cb-prev');
    if (!preview) return;
    if (!cdeKey) {
      preview.innerHTML = '';
      return;
    }
    const pvs = loadedPvs(cdeKey);
    let rows = '<div class="seg-pv-none">Loading…</div>';
    if (pvLoadFailed.has(cdeKey)) rows = '<div class="seg-pv-none">The permissible values did not load.</div>';
    else if (pvs) rows = pvs.map((pv) => `<div class="seg-pv-row">${_esc(pv)}</div>`).join('');
    preview.innerHTML = `
      <h3 class="seg-cb-title">${_esc(labelOf(cdeKey))}</h3>
      <div class="seg-pv-sec">Permissible values</div>
      <div class="seg-cb-pvs">${rows}</div>
    `;
    if (pvs) return;
    clearTimeout(peekTimer);
    peekTimer = setTimeout(() => {
      void ensurePvs(cdeKey).then(() => {
        if (ui.openSlot !== null && peekKey(browserOrder()) === cdeKey) renderPvPreview(cdeKey);
      });
    }, PV_PEEK_DELAY_MS);
  };

  const setPeek = (cdeKey) => {
    if (ui.peek === cdeKey) return;
    ui.peek = cdeKey;
    areaEl.querySelectorAll('.seg-cde-list .dd-opt').forEach((el) => {
      el.classList.toggle('is-peek', /** @type {HTMLElement} */ (el).dataset.cde === cdeKey && !el.classList.contains('is-sel'));
    });
    markActiveCde(cdeKey);
    renderPvPreview(cdeKey);
  };

  /* ─── Area: check and results ─────────────────────────── */
  const gridColumns = (count) => `minmax(200px,1.1fr) 18px ${Array.from({ length: count }, () => 'minmax(0,1fr)').join(' ')}`;

  const checkHtml = () => {
    if (ui.phase === PHASE.CHECKING) {
      return `
        <div class="seg-check is-entering">
          <div class="seg-chk-status" role="status">Checking ${_plural(checkCount, 'value')}…</div>
          <div class="seg-pline is-on" aria-hidden="true"><span class="seg-pline-fill"></span></div>
        </div>
      `;
    }
    const stale = isStale(draft);
    const fixing = ui.fixing && !stale;
    const columns = gridColumns(draft.checkedSlots.length);
    const heads = draft.checkedSlots.map((cdeKey, index) => `<span class="seg-h" role="columnheader"><span class="seg-lt seg-lt--${_letterClass(index)}">${LETTERS[index]}</span><span class="seg-h-name">${_esc(labelOf(cdeKey))}</span></span>`).join('');
    const rows = [
      ...draft.results.map((sample, rowIndex) => resultRowHtml(sample, rowIndex, columns, fixing)),
      ...draft.added.map((row, rowIndex) => addedRowHtml(row, rowIndex, columns, fixing)),
    ].join('');
    const actions = fixing
      ? `<button type="button" class="seg-add-example" data-seg="add-example">+ Example</button>
         <div class="seg-fix-bar"><span class="seg-hint">Correct these results or add examples to guide how these values are handled.</span><button type="button" class="seg-link-btn" data-seg="end-fix">Done</button></div>`
      : (stale ? '' : '<button type="button" class="seg-link-btn seg-fix-link" data-seg="start-fix">Fix results</button>');
    return `
      <div class="seg-check${ui.resultsArrived ? ' is-entering' : ''}">
        <div class="seg-chk-status" role="status"></div>
        <div class="seg-pline" aria-hidden="true"></div>
        <div class="seg-stage${stale ? ' is-stale' : ''}">
          <div class="seg-grid" role="table" aria-label="Check results">
            <div class="seg-row seg-row--head" role="row" style="grid-template-columns:${columns}"><span class="seg-h" role="columnheader">${_esc(column.label)}</span><span aria-hidden="true"></span>${heads}</div>
            ${rows}
          </div>
          ${actions}
        </div>
      </div>
    `;
  };

  const cellHtml = (rowId, cdeKey, index, shown, mine, fixing) => {
    const body = fixing
      ? comboHtml(rowId, cdeKey, shown, labelOf(cdeKey), mine)
      : (shown === '' ? '<span class="seg-dash">—</span>' : `<span class="seg-val${mine ? ' is-you' : ''}">${_esc(shown)}</span>`);
    return `<span class="seg-cell seg-lc--${_letterClass(index)}" role="cell">${body}</span>`;
  };

  const comboListId = (rowId, field) => `${idPrefix}-${rowId}-${field === VALUE_FIELD ? 'value' : draft.checkedSlots.indexOf(field)}`;

  const comboHtml = (rowId, field, value, label, mine) => `
    <span class="seg-fix-wrap" data-row="${rowId}" data-field="${_esc(field)}">
      <input class="seg-fix-in${mine ? ' is-you' : ''}${field === VALUE_FIELD ? ' seg-fix-in--raw' : ''}" type="text" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${comboListId(rowId, field)}" aria-label="${_esc(label)}" placeholder="Search…" autocomplete="off" value="${_esc(value)}" />
    </span>
  `;

  const resultRowHtml = (sample, rowIndex, columns, fixing) => {
    const corrections = draft.corrections.get(sample.source_value);
    const guides = correctionIsExample(draft, sample);
    const cells = draft.checkedSlots.map((cdeKey, index) => {
      const mine = corrections?.has(cdeKey) ?? false;
      const shown = mine ? corrections.get(cdeKey) : (resultPart(draft, sample, cdeKey) ?? '');
      return cellHtml(resultRowId(rowIndex), cdeKey, index, shown, mine, fixing);
    }).join('');
    return `
      <div class="seg-row${ui.resultsArrived ? ' is-in' : ''}${guides ? ' is-you' : ''}" role="row" style="grid-template-columns:${columns};animation-delay:${rowIndex * 120}ms">
        <span class="seg-src" role="cell">${guides ? '<span class="seg-you-dot" title="Guides the next check"></span>' : ''}<span class="seg-cut">${_esc(sample.source_value)}</span></span>
        <span class="seg-ind" aria-hidden="true">→</span>${cells}
      </div>
    `;
  };

  const addedRowHtml = (row, rowIndex, columns, fixing) => {
    const rowId = addedRowId(rowIndex);
    const usable = row.value.trim() !== '' && exampleParts(draft, row.parts) !== null;
    if (!fixing && !usable) return '';
    const source = fixing
      ? `${comboHtml(rowId, VALUE_FIELD, row.value, `Example ${rowIndex + 1} value`, true)}<button type="button" class="seg-icon-btn" data-seg="remove-example" data-index="${rowIndex}" aria-label="Remove example ${rowIndex + 1}">${CLOSE_ICON}</button>`
      : `<span class="seg-you-dot" title="Guides the next check"></span><span class="seg-cut">${_esc(row.value)}</span>`;
    const cells = draft.checkedSlots.map((cdeKey, index) => cellHtml(rowId, cdeKey, index, row.parts.get(cdeKey) ?? '', true, fixing)).join('');
    return `
      <div class="seg-row is-you" role="row" style="grid-template-columns:${columns}">
        <span class="seg-src" role="cell">${source}</span>
        <span class="seg-ind" aria-hidden="true">→</span>${cells}
      </div>
    `;
  };

  /* ─── Fix comboboxes ──────────────────────────────────── */
  const comboOptions = (rowId, field, query) => {
    if (field === VALUE_FIELD) return _rank(query, freeValues(draft, values, rowId), (value) => [value]);
    return _rank(query, loadedPvs(field) ?? [], (value) => [value]);
  };

  const renderComboList = (wrap) => {
    wrap.querySelector('.seg-pv-list')?.remove();
    const input = wrap.querySelector('input');
    const { row, field } = wrap.dataset;
    const open = ui.activeCell?.row === row && ui.activeCell?.field === field;
    input.setAttribute('aria-expanded', String(open));
    input.removeAttribute('aria-activedescendant');
    wrap.classList.toggle('is-open', open);
    if (!open) return;
    if (field !== VALUE_FIELD && !loadedPvs(field)) {
      void ensurePvs(field).then(() => { if (wrap.isConnected) renderComboList(wrap); });
    }
    const listId = comboListId(row, field);
    const optionsHtml = comboOptions(row, field, input.value).slice(0, MAX_LIST_OPTIONS)
      .map((value, index) => `<button type="button" tabindex="-1" id="${listId}-${index}" class="seg-pv-opt${field === VALUE_FIELD ? ' seg-pv-opt--raw' : ''}" role="option" aria-selected="false" data-seg="pick-option" data-value="${_esc(value)}">${_esc(value)}</button>`);
    const list = document.createElement('div');
    list.className = 'seg-pv-list';
    list.id = listId;
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', field === VALUE_FIELD ? `Values in ${column.label}` : `${labelOf(field)} permissible values`);
    list.innerHTML = optionsHtml.length ? optionsHtml.join('') : '<div class="seg-pv-none">No match. Kept as typed.</div>';
    wrap.appendChild(list);
  };

  const closeCombo = () => {
    if (!ui.activeCell) return;
    ui.activeCell = null;
    areaEl.querySelectorAll('.seg-fix-wrap').forEach(renderComboList);
  };

  /* ─── Rendering ───────────────────────────────────────── */
  const renderArea = () => {
    const browsing = ui.openSlot !== null;
    areaEl.className = `seg-area${browsing ? ' is-browse' : ''}`;
    if (browsing) {
      areaEl.innerHTML = browseHtml();
      renderCdeList();
    } else if (ui.phase === PHASE.CHECKING || ui.phase === PHASE.DONE) {
      areaEl.innerHTML = checkHtml();
      ui.resultsArrived = false;
    } else {
      areaEl.innerHTML = introHtml(ui.phase === PHASE.LEAVING);
    }
    if (ui.error) areaEl.insertAdjacentHTML('afterbegin', `<p class="seg-error" role="alert">${_esc(ui.error)}</p>`);
  };

  const renderFoot = () => {
    footEl.classList.toggle('hidden', ui.openSlot !== null);
    const reason = applyBlockedReason(draft, labelOf);
    footEl.innerHTML = `
      ${existing && onRemove ? '<button type="button" class="seg-link-btn seg-link-btn--danger" data-seg="remove" aria-label="Remove segmentation">Remove</button>' : ''}
      <span class="seg-foot-sp"></span>
      ${reason && allFilled(draft) ? `<span class="seg-foot-reason">${_esc(reason)}</span>` : ''}
      <button type="button" class="seg-btn-apply" data-seg="apply" ${reason ? `disabled title="${_esc(reason)}"` : ''}>Apply</button>
    `;
  };

  const render = () => {
    if (closed) return;
    renderSentence();
    renderArea();
    renderFoot();
  };

  const focusSlot = (index) => {
    /** @type {HTMLElement | null} */ (root.querySelector(`[data-seg="toggle-slot"][data-index="${index}"]`))?.focus();
  };

  /* ─── Actions ─────────────────────────────────────────── */
  const closeLists = () => {
    clearTimeout(pickTimer);
    Object.assign(ui, { openSlot: null, query: '', peek: null, valueOpen: false, valueQuery: '', activeCell: null });
  };

  const openSlot = (index) => {
    const wasOpen = ui.openSlot === index;
    closeLists();
    if (!wasOpen) ui.openSlot = index;
    render();
    if (wasOpen) focusSlot(index);
    else /** @type {HTMLElement | null} */ (root.querySelector('.seg-cde-search'))?.focus();
  };

  const pickCde = (cdeKey) => {
    const index = ui.openSlot;
    if (index === null) return;
    draft = withSlot(draft, index, cdeKey);
    ui.peek = cdeKey;
    renderSentence();
    renderCdeList();
    renderFoot();
    clearTimeout(pickTimer);
    pickTimer = setTimeout(() => {
      if (ui.openSlot !== index) return;
      closeLists();
      render();
      focusSlot(index);
    }, PICK_CLOSE_MS);
  };

  const check = async () => {
    if (checkTitle() || ui.phase === PHASE.CHECKING || ui.phase === PHASE.LEAVING) return;
    const slotsAtCheck = [...draft.slots];
    const fromIntro = ui.phase === PHASE.IDLE && !reducedMotion;
    const previous = ui.phase;
    closeLists();
    ui.fixing = false;
    ui.error = '';
    // Settle the request at once, so a failure during the intro fade is not an unhandled rejection.
    const request = runCheck(checkBody(draft, labelOf)).then(
      (response) => ({ samples: response.samples ?? [] }),
      () => null,
    );
    if (fromIntro) {
      ui.phase = PHASE.LEAVING;
      render();
      await _sleep(EXAMPLE_LEAVE_MS);
    }
    ui.phase = PHASE.CHECKING;
    render();
    const outcome = await request;
    if (closed) return;
    if (outcome) {
      draft = withResults(draft, outcome.samples, slotsAtCheck);
      ui.phase = PHASE.DONE;
      ui.resultsArrived = true;
    } else {
      ui.error = CHECK_FAILED;
      ui.phase = previous === PHASE.DONE ? PHASE.DONE : PHASE.IDLE;
    }
    render();
  };

  const addExample = () => {
    draft = withAddedRow(draft);
    const rowId = addedRowId(draft.added.length - 1);
    ui.activeCell = { row: rowId, field: VALUE_FIELD };
    render();
    const wrap = areaEl.querySelector(`.seg-fix-wrap[data-row="${rowId}"][data-field="${VALUE_FIELD}"]`);
    if (!wrap) return;
    renderComboList(wrap);
    wrap.querySelector('input').focus();
  };

  const apply = () => {
    if (applyBlockedReason(draft, labelOf)) return;
    const result = { spec: { parts: specParts(draft, labelOf), examples: examples(draft) }, preferredValue: draft.value };
    close();
    onApply(result);
  };

  const close = () => {
    if (closed) return;
    closed = true;
    clearTimeout(pickTimer);
    clearTimeout(peekTimer);
    if (root.open) root.close();
    root.remove();
    onClose?.();
  };

  const actions = {
    close,
    'toggle-slot': (el) => openSlot(Number(el.dataset.index)),
    'remove-slot': (el) => {
      draft = withoutSlot(draft, Number(el.dataset.index));
      closeLists();
      render();
    },
    'add-slot': () => {
      if (draft.slots.length >= MAX_PARTS) return;
      draft = withAnotherSlot(draft);
      openSlot(draft.slots.length - 1);
    },
    'toggle-value': () => {
      const wasOpen = ui.valueOpen;
      closeLists();
      ui.valueOpen = !wasOpen;
      render();
      /** @type {HTMLElement | null} */ (sentEl.querySelector('.seg-value-search'))?.focus();
    },
    'pick-value': (el) => {
      draft = withValue(draft, el.dataset.value);
      closeLists();
      render();
      /** @type {HTMLElement | null} */ (sentEl.querySelector('.seg-vchip'))?.focus();
    },
    'pick-cde': (el) => pickCde(el.dataset.cde),
    check: () => { void check(); },
    'start-fix': () => {
      ui.fixing = true;
      draft.checkedSlots.forEach((cdeKey) => { void ensurePvs(cdeKey); });
      render();
    },
    'end-fix': () => {
      ui.fixing = false;
      ui.activeCell = null;
      render();
    },
    'add-example': addExample,
    'remove-example': (el) => {
      draft = withoutAddedRow(draft, Number(el.dataset.index));
      ui.activeCell = null;
      render();
    },
    'pick-option': (el) => {
      const wrap = el.closest('.seg-fix-wrap');
      const input = wrap.querySelector('input');
      input.value = el.dataset.value;
      draft = withCell(draft, wrap.dataset.row, wrap.dataset.field, el.dataset.value);
      // Focus first: focusing the input opens its list, and the pick then closes it.
      input.focus();
      closeCombo();
    },
    apply,
    remove: () => {
      close();
      onRemove?.();
    },
  };

  /* ─── Events ──────────────────────────────────────────── */
  root.addEventListener('click', (event) => {
    const target = /** @type {HTMLElement} */ (event.target);
    // A click on the backdrop lands on the dialog itself; it does not close the dialog.
    if (target === root) return;
    const actionEl = target.closest('[data-seg]');
    if (ui.activeCell && !target.closest('.seg-fix-wrap')) closeCombo();
    if (ui.openSlot !== null && !target.closest('.seg-cb') && !target.closest('[data-seg="toggle-slot"]') && !actionEl) {
      closeLists();
      render();
      return;
    }
    if (ui.valueOpen && !target.closest('.seg-vwrap')) {
      closeLists();
      render();
    }
    if (!actionEl) return;
    actions[/** @type {HTMLElement} */ (actionEl).dataset.seg]?.(actionEl);
  });

  root.addEventListener('mouseover', (event) => {
    const option = /** @type {HTMLElement} */ (event.target).closest('[data-seg="pick-cde"]');
    if (option) setPeek(/** @type {HTMLElement} */ (option).dataset.cde);
  });

  root.addEventListener('focusin', (event) => {
    const target = /** @type {HTMLElement} */ (event.target);
    const option = target.closest('[data-seg="pick-cde"]');
    if (option) setPeek(/** @type {HTMLElement} */ (option).dataset.cde);
    const wrap = /** @type {HTMLElement | null} */ (target.closest('.seg-fix-wrap'));
    if (!wrap || target.tagName !== 'INPUT') return;
    ui.activeCell = { row: wrap.dataset.row, field: wrap.dataset.field };
    areaEl.querySelectorAll('.seg-fix-wrap').forEach(renderComboList);
  });

  root.addEventListener('input', (event) => {
    const target = /** @type {HTMLInputElement} */ (event.target);
    if (target.classList.contains('seg-cde-search')) {
      ui.query = target.value;
      ui.peek = null;
      renderCdeList();
      return;
    }
    if (target.classList.contains('seg-value-search')) {
      ui.valueQuery = target.value;
      renderValueOptions();
      return;
    }
    const wrap = /** @type {HTMLElement | null} */ (target.closest('.seg-fix-wrap'));
    if (!wrap) return;
    draft = withCell(draft, wrap.dataset.row, wrap.dataset.field, target.value);
    ui.activeCell = { row: wrap.dataset.row, field: wrap.dataset.field };
    renderComboList(wrap);
  });

  // The dialog decides what Escape closes: an open list first, then the dialog.
  root.addEventListener('cancel', (event) => event.preventDefault());

  root.addEventListener('keydown', (event) => {
    event.stopPropagation();
    const target = /** @type {HTMLInputElement} */ (event.target);
    if (event.key === 'Escape') {
      event.preventDefault();
      onEscape();
      return;
    }
    // In the CDE list, only the search box and the options take the arrows and Enter;
    // Enter on Close or a slot's remove button keeps its own meaning.
    if (ui.openSlot !== null && (target.classList.contains('seg-cde-search') || target.closest('[data-seg="pick-cde"]'))) {
      onBrowserKey(event);
      return;
    }
    if (target.classList.contains('seg-value-search')) {
      if (_listboxKey(target, sentEl.querySelector('.seg-vpop-list'), event.key)) event.preventDefault();
      return;
    }
    const wrap = target.closest('.seg-fix-wrap');
    if (wrap && _listboxKey(target, wrap.querySelector('.seg-pv-list'), event.key)) event.preventDefault();
  });

  const onEscape = () => {
    if (ui.activeCell) {
      closeCombo();
      return;
    }
    if (ui.openSlot !== null || ui.valueOpen) {
      const index = ui.openSlot;
      closeLists();
      render();
      if (index !== null) focusSlot(index);
      return;
    }
    close();
  };

  /** In the CDE list, the arrows move the preview and Enter chooses the previewed CDE. */
  const onBrowserKey = (event) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key] ?? 0;
    if (event.key !== 'Enter' && !step) return;
    const order = browserOrder();
    const peek = peekKey(order);
    if (!peek) return;
    event.preventDefault();
    if (event.key === 'Enter') {
      pickCde(peek);
      return;
    }
    const keys = order.all.map((cde) => cde.key);
    const next = keys[Math.max(0, Math.min(keys.length - 1, keys.indexOf(peek) + step))];
    setPeek(next);
    areaEl.querySelector(`[data-seg="pick-cde"][data-cde="${CSS.escape(next)}"]`)?.scrollIntoView?.({ block: 'nearest' });
  };

  document.body.appendChild(root);
  root.showModal();
  render();
  const firstEmpty = draft.slots.findIndex((cdeKey) => !cdeKey);
  focusSlot(firstEmpty >= 0 ? firstEmpty : 0);
  return { element: root, close };
};
