/**
 * Stage 2 segmentation dialog: split one column's values into 2 to 6 parts.
 *
 * The sentence at the top is the control: "Split values like ‹value› into
 * [A] and [B] + another". The area below shows one thing at a time: the
 * example animation, the CDE list for an open slot, or the check results.
 *
 * The dialog owns only its draft. The caller supplies the column's values, the
 * PV CDEs, and functions that load PVs and run the check, and it receives the
 * finished segmentation through `onApply`.
 */
import { escapeHtml } from '/assets/shared/html.js';
import { prepareSearchCandidate, scoreSearch } from '/assets/shared/fuzzy-search.js';

const LETTERS = ['A', 'B', 'C', 'D', 'E', 'F'];
const MIN_PARTS = 2;
const MAX_PARTS = LETTERS.length;
const SAMPLE_COUNT = 3;
const PICK_CLOSE_MS = 250;
const EXAMPLE_LEAVE_MS = 350;
const PV_PEEK_DELAY_MS = 120;
const MAX_LIST_OPTIONS = 100;
const VALUE_FIELD = '__value__';
const CHECK_FAILED = 'The check did not finish. Please try again.';

const PHASE = { IDLE: 'idle', LEAVING: 'leaving', CHECKING: 'checking', DONE: 'done' };

const SPLIT_ICON = '<svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1.5 8h5"/><path d="M6.5 8l4.5-4h3"/><path d="M6.5 8l4.5 4h3"/><path d="M12.5 2.5l1.5 1.5-1.5 1.5"/><path d="M12.5 10.5l1.5 1.5-1.5 1.5"/></svg>';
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
const _isBlank = (value) => String(value ?? '').trim() === '';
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
  const checkCount = Math.min(SAMPLE_COUNT, values.length) || SAMPLE_COUNT;

  const draft = {
    slots: existing ? existing.spec.parts.map((part) => part.cde_key) : [null, null],
    value: existing?.preferredValue ?? values[0] ?? '',
    corrections: new Map(),
    added: existing ? _addedFromExamples(existing.spec) : [],
    results: null,
    checkedSlots: null,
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
  let pickTimer = null;
  let peekTimer = null;
  let closed = false;

  const root = document.createElement('div');
  root.className = 'seg-dialog';
  root.innerHTML = `
    <div class="seg-backdrop" aria-hidden="true"></div>
    <div class="seg-card" role="dialog" aria-modal="true" aria-labelledby="segDialogTitle">
      <div class="seg-top">
        <h2 class="seg-title" id="segDialogTitle"><span class="seg-title-ico">${SPLIT_ICON}</span><span><span class="sr-only">Split </span><span class="seg-colname">${_esc(column.label)}</span></span></h2>
        <button type="button" class="seg-icon-btn" data-seg="close" aria-label="Close">${CLOSE_ICON}</button>
      </div>
      <div class="seg-sent" role="group" aria-label="What to split the value into"></div>
      <div class="seg-area"></div>
      <div class="seg-foot"></div>
    </div>
  `;
  const sentEl = root.querySelector('.seg-sent');
  const areaEl = root.querySelector('.seg-area');
  const footEl = root.querySelector('.seg-foot');

  /* ─── Draft rules ─────────────────────────────────────── */
  const allFilled = () => draft.slots.length >= MIN_PARTS && draft.slots.every(Boolean);
  const isStale = () => draft.phase === PHASE.DONE
    && draft.checkedSlots.join('\n') !== draft.slots.join('\n');
  const cdeLabel = (key) => cdeByKey.get(key)?.label ?? key;
  const letterOfCde = (key) => {
    const index = draft.slots.indexOf(key);
    return index >= 0 ? LETTERS[index] : null;
  };
  const resultPart = (sample, cdeKey) => {
    const index = draft.checkedSlots.indexOf(cdeKey);
    return index >= 0 ? sample.parts[LETTERS[index]] ?? null : null;
  };

  /** Parts keyed by the current letters; a blank part means the value has no such part. */
  const lettered = (partsByCde) => {
    const parts = {};
    for (const [cdeKey, value] of partsByCde) {
      const letter = letterOfCde(cdeKey);
      if (letter && !_isBlank(value)) parts[letter] = value;
    }
    return parts;
  };

  /** Corrected result rows and added rows, as the spec's examples. A later row for the same value wins. */
  const examples = () => {
    const byValue = new Map();
    for (const sample of draft.results ?? []) {
      const corrections = draft.corrections.get(sample.source_value);
      if (!corrections) continue;
      const merged = new Map(draft.checkedSlots.map((cdeKey) => [cdeKey, resultPart(sample, cdeKey) ?? '']));
      for (const [cdeKey, value] of corrections) merged.set(cdeKey, value);
      byValue.set(sample.source_value, lettered(merged));
    }
    for (const row of draft.added) {
      if (_isBlank(row.value)) continue;
      const parts = lettered(row.parts);
      if (Object.keys(parts).length) byValue.set(row.value, parts);
    }
    return [...byValue].map(([sourceValue, parts]) => ({ source_value: sourceValue, parts }));
  };

  /** Output names follow the save path's rules: trimmed, and different for each part. */
  const applyBlockedReason = () => {
    if (!allFilled()) return 'Pick a CDE for each slot';
    const names = specParts().map((part) => part.output_name.trim());
    return new Set(names).size === names.length ? '' : 'Each part needs a different output name';
  };

  const specParts = () => draft.slots.map((cdeKey, index) => ({
    letter: LETTERS[index], cde_key: cdeKey, output_name: cdeLabel(cdeKey),
  }));

  /** An added row for a value the check returned becomes that row's correction. */
  const foldAddedIntoResults = () => {
    const sampled = new Set(draft.results.map((sample) => sample.source_value));
    draft.added = draft.added.filter((row) => {
      if (!sampled.has(row.value)) return true;
      draft.corrections.set(row.value, new Map(draft.checkedSlots.map((cdeKey) => [cdeKey, row.parts.get(cdeKey) ?? ''])));
      return false;
    });
  };

  const ensurePvs = (cdeKey) => {
    if (pvsByCde.has(cdeKey)) return Promise.resolve(pvsByCde.get(cdeKey));
    const pending = loadPvs(cdeKey).then((pvs) => {
      pvsByCde.set(cdeKey, pvs ?? []);
      return pvsByCde.get(cdeKey);
    }).catch(() => {
      pvsByCde.delete(cdeKey);
      return [];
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
    const open = draft.openSlot === index;
    const count = draft.slots.length;
    const join = index < count - 2 ? ',' : (index === count - 2 ? 'and' : '');
    const classes = ['seg-slot', `seg-sl--${_letterClass(index)}`, cdeKey ? 'is-filled' : '', open ? 'is-open' : '']
      .filter(Boolean).join(' ');
    const name = cdeKey
      ? `<span class="seg-slot-name">${_esc(cdeLabel(cdeKey))}</span>`
      : '<span class="seg-slot-ph">pick a CDE</span>';
    const remove = count > MIN_PARTS
      ? `<button type="button" class="seg-slot-x" data-seg="remove-slot" data-index="${index}" aria-label="Remove part ${letter}">${CLOSE_ICON}</button>`
      : '';
    return `
      <span class="seg-slot-wrap">
        <button type="button" class="${classes}" data-seg="toggle-slot" data-index="${index}" aria-expanded="${open}" aria-label="Part ${letter}: ${_esc(cdeKey ? cdeLabel(cdeKey) : 'no CDE chosen')}">
          <span class="seg-lt seg-lt--${_letterClass(index)}" aria-hidden="true">${letter}</span>${name}<span class="seg-caret" aria-hidden="true">▾</span>
        </button>${remove}${join ? `<span class="seg-sw">${join}</span>` : ''}
      </span>
    `;
  };

  const renderSentence = () => {
    const filled = allFilled();
    const busy = draft.phase === PHASE.CHECKING || draft.phase === PHASE.LEAVING;
    const label = draft.checkedSlots ? 'Check again' : `Check ${checkCount} values`;
    sentEl.innerHTML = `
      <span class="seg-sw">Split values like</span>
      <span class="seg-vwrap${draft.valueOpen ? ' is-open' : ''}">
        <button type="button" class="seg-vchip" data-seg="toggle-value" aria-haspopup="listbox" aria-expanded="${draft.valueOpen}" aria-label="Example value ${_esc(draft.value)}. Change it."><span class="seg-vchip-text">“${_esc(draft.value)}”</span><span class="seg-caret" aria-hidden="true">▾</span></button>
        ${draft.valueOpen ? valuePopoverHtml() : ''}
      </span>
      <span class="seg-sw">into</span>
      ${draft.slots.map(slotHtml).join('')}
      ${draft.slots.length < MAX_PARTS ? '<button type="button" class="seg-another" data-seg="add-slot">+ another</button>' : ''}
      <span class="seg-sent-act">
        ${isStale() ? '<span class="seg-stale">CDEs changed</span>' : ''}
        <button type="button" class="seg-btn-check" data-seg="check" ${filled && !busy ? '' : 'disabled'} ${filled ? '' : 'title="Pick a CDE for each slot"'}>${label}</button>
      </span>
    `;
    if (draft.valueOpen) renderValueOptions();
  };

  const valuePopoverHtml = () => `
    <div class="seg-vpop">
      <div class="dd-search"><input type="search" class="seg-value-search" placeholder="Search…" aria-label="Search values in this column" autocomplete="off" value="${_esc(draft.valueQuery)}" /></div>
      <div class="seg-pv-sec">${_esc(`${values.length} distinct`)}</div>
      <div class="seg-vpop-list" role="listbox" aria-label="Values in ${_esc(column.label)}"></div>
    </div>
  `;

  const renderValueOptions = () => {
    const list = sentEl.querySelector('.seg-vpop-list');
    if (!list) return;
    const ranked = _rank(draft.valueQuery, values, (value) => [value]).slice(0, MAX_LIST_OPTIONS);
    list.innerHTML = ranked.length
      ? ranked.map((value) => `<button type="button" class="seg-pv-opt seg-pv-opt--raw${value === draft.value ? ' is-current' : ''}" role="option" aria-selected="${value === draft.value}" data-seg="pick-value" data-value="${_esc(value)}">${_esc(value)}</button>`).join('')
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
    const index = draft.openSlot;
    const usable = (key) => !draft.slots.includes(key) || draft.slots[index] === key;
    const rank = (list) => _rank(draft.query, list.filter((cde) => usable(cde.key)), (cde) => [cde.label, cde.key, cde.description]);
    const aiSet = new Set(aiKeys);
    const ai = rank(aiKeys.map((key) => cdeByKey.get(key)).filter(Boolean));
    const rest = rank(cdes.filter((cde) => !aiSet.has(cde.key)));
    return { ai, rest, all: [...ai, ...rest] };
  };

  const peekKey = (order) => {
    const keys = order.all.map((cde) => cde.key);
    if (keys.includes(draft.peek)) return draft.peek;
    if (keys.includes(draft.slots[draft.openSlot])) return draft.slots[draft.openSlot];
    return keys[0] ?? null;
  };

  const browseHtml = () => {
    const index = draft.openSlot;
    return `
      <div class="seg-cb" role="group" aria-label="Common data element for part ${LETTERS[index]}">
        <div class="seg-cb-list">
          <div class="seg-cb-head"><span class="seg-lt seg-lt--${_letterClass(index)}" aria-hidden="true">${LETTERS[index]}</span><div class="dd-search"><input type="search" class="seg-cde-search" placeholder="Search…" aria-label="Search common data elements" autocomplete="off" value="${_esc(draft.query)}" /></div></div>
          <div class="dd-list seg-cde-list" role="listbox" aria-label="Common data elements with permissible values"></div>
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
    const index = draft.openSlot;
    const option = (cde, kind) => {
      const selected = draft.slots[index] === cde.key;
      const classes = ['dd-opt', kind, selected ? `is-sel seg-lc--${_letterClass(index)}` : '', !selected && cde.key === peek ? 'is-peek' : '']
        .filter(Boolean).join(' ');
      return `<button type="button" class="${classes}" role="option" aria-selected="${selected}" data-seg="pick-cde" data-cde="${_esc(cde.key)}"><span class="dd-row"><span class="name">${_esc(cde.label)}</span>${selected ? '<span class="seg-dd-check" aria-hidden="true">✓</span>' : ''}</span>${cde.description ? `<span class="dd-desc">${_esc(cde.description)}</span>` : ''}</button>`;
    };
    const section = (label, options, kind) => (options.length
      ? `<section class="dd-section"><div class="dd-section-label">${_esc(label)}</div>${options.map((cde) => option(cde, kind)).join('')}</section>`
      : '');
    list.innerHTML = order.all.length
      ? section('AI suggestions', order.ai, 'ai') + section('Common data elements with permissible values', order.rest, 'alt')
      : `<div class="dd-empty">No match</div>`;
    renderPvPreview(peek);
  };

  const renderPvPreview = (cdeKey) => {
    const preview = areaEl.querySelector('.seg-cb-prev');
    if (!preview) return;
    if (!cdeKey) {
      preview.innerHTML = '';
      return;
    }
    const pvs = loadedPvs(cdeKey);
    const rows = pvs
      ? pvs.map((pv) => `<div class="seg-pv-row">${_esc(pv)}</div>`).join('')
      : '<div class="seg-pv-none">Loading…</div>';
    preview.innerHTML = `
      <h3 class="seg-cb-title">${_esc(cdeLabel(cdeKey))}</h3>
      <div class="seg-pv-sec">Permissible values</div>
      <div class="seg-cb-pvs">${rows}</div>
    `;
    if (pvs) return;
    clearTimeout(peekTimer);
    peekTimer = setTimeout(() => {
      void ensurePvs(cdeKey).then(() => {
        if (draft.openSlot !== null && peekKey(browserOrder()) === cdeKey) renderPvPreview(cdeKey);
      });
    }, PV_PEEK_DELAY_MS);
  };

  const setPeek = (cdeKey) => {
    if (draft.peek === cdeKey) return;
    draft.peek = cdeKey;
    areaEl.querySelectorAll('.seg-cde-list .dd-opt').forEach((el) => {
      el.classList.toggle('is-peek', el.dataset.cde === cdeKey && !el.classList.contains('is-sel'));
    });
    renderPvPreview(cdeKey);
  };

  /* ─── Area: check and results ─────────────────────────── */
  const gridColumns = (count) => `minmax(200px,1.1fr) 18px ${Array.from({ length: count }, () => 'minmax(0,1fr)').join(' ')}`;

  const checkHtml = () => {
    if (draft.phase === PHASE.CHECKING) {
      return `
        <div class="seg-check is-entering">
          <div class="seg-chk-status" role="status">Checking ${_plural(checkCount, 'value')}…</div>
          <div class="seg-pline is-on" aria-hidden="true"><span class="seg-pline-fill"></span></div>
        </div>
      `;
    }
    const stale = isStale();
    const fixing = draft.fixing && !stale;
    const columns = gridColumns(draft.checkedSlots.length);
    const heads = draft.checkedSlots.map((cdeKey, index) => `<span class="seg-h" role="columnheader"><span class="seg-lt seg-lt--${_letterClass(index)}">${LETTERS[index]}</span><span class="seg-h-name">${_esc(cdeLabel(cdeKey))}</span></span>`).join('');
    const rows = [
      ...draft.results.map((sample, rowIndex) => resultRowHtml(sample, rowIndex, columns, fixing)),
      ...draft.added.map((row, rowIndex) => addedRowHtml(row, rowIndex, columns, fixing)),
    ].join('');
    const actions = fixing
      ? `<button type="button" class="seg-add-example" data-seg="add-example">+ Example</button>
         <div class="seg-fix-bar"><span class="seg-hint">Correct these results or add examples to guide how these values are handled.</span><button type="button" class="seg-link-btn" data-seg="end-fix">Done</button></div>`
      : (stale ? '' : '<button type="button" class="seg-link-btn seg-fix-link" data-seg="start-fix">Fix results</button>');
    return `
      <div class="seg-check${draft.resultsArrived ? ' is-entering' : ''}">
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
    if (fixing) {
      return `<span class="seg-cell seg-lc--${_letterClass(index)}" role="cell">${comboHtml(rowId, cdeKey, shown, `${cdeLabel(cdeKey)}`, mine)}</span>`;
    }
    const view = shown === ''
      ? '<span class="seg-dash">—</span>'
      : `<span class="seg-val${mine ? ' is-you' : ''}">${_esc(shown)}</span>`;
    return `<span class="seg-cell seg-lc--${_letterClass(index)}" role="cell">${view}</span>`;
  };

  const comboHtml = (rowId, field, value, label, mine) => `
    <span class="seg-fix-wrap" data-row="${rowId}" data-field="${_esc(field)}">
      <input class="seg-fix-in${mine ? ' is-you' : ''}${field === VALUE_FIELD ? ' seg-fix-in--raw' : ''}" type="text" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-label="${_esc(label)}" placeholder="Search…" autocomplete="off" value="${_esc(value)}" />
    </span>
  `;

  const resultRowHtml = (sample, rowIndex, columns, fixing) => {
    const corrections = draft.corrections.get(sample.source_value);
    const cells = draft.checkedSlots.map((cdeKey, index) => {
      const mine = corrections?.has(cdeKey) ?? false;
      const shown = mine ? corrections.get(cdeKey) : (resultPart(sample, cdeKey) ?? '');
      return cellHtml(`r${rowIndex}`, cdeKey, index, shown, mine, fixing);
    }).join('');
    return `
      <div class="seg-row${draft.resultsArrived ? ' is-in' : ''}${corrections ? ' is-you' : ''}" role="row" style="grid-template-columns:${columns};animation-delay:${rowIndex * 120}ms">
        <span class="seg-src" role="cell">${corrections ? '<span class="seg-you-dot" title="Guides the next check"></span>' : ''}<span class="seg-cut">${_esc(sample.source_value)}</span></span>
        <span class="seg-ind" aria-hidden="true">→</span>${cells}
      </div>
    `;
  };

  const addedRowHtml = (row, rowIndex, columns, fixing) => {
    if (!fixing && (_isBlank(row.value) || !Object.keys(lettered(row.parts)).length)) return '';
    const source = fixing
      ? `${comboHtml(`a${rowIndex}`, VALUE_FIELD, row.value, `Example ${rowIndex + 1} value`, true)}<button type="button" class="seg-icon-btn" data-seg="remove-example" data-index="${rowIndex}" aria-label="Remove example ${rowIndex + 1}">${CLOSE_ICON}</button>`
      : `<span class="seg-you-dot" title="Guides the next check"></span><span class="seg-cut">${_esc(row.value)}</span>`;
    const cells = draft.checkedSlots.map((cdeKey, index) => cellHtml(`a${rowIndex}`, cdeKey, index, row.parts.get(cdeKey) ?? '', true, fixing)).join('');
    return `
      <div class="seg-row is-you" role="row" style="grid-template-columns:${columns}">
        <span class="seg-src" role="cell">${source}</span>
        <span class="seg-ind" aria-hidden="true">→</span>${cells}
      </div>
    `;
  };

  /* ─── Fix comboboxes ──────────────────────────────────── */
  const rowFor = (rowId) => {
    const index = Number(rowId.slice(1));
    if (rowId.startsWith('a')) return { added: draft.added[index] };
    return { sample: draft.results[index] };
  };

  const comboOptions = (rowId, field, query) => {
    if (field !== VALUE_FIELD) return loadedPvs(field) ?? [];
    const taken = new Set([
      ...draft.results.map((sample) => sample.source_value),
      ...draft.added.filter((_, index) => `a${index}` !== rowId).map((row) => row.value),
    ]);
    return _rank(query, values.filter((value) => !taken.has(value)), (value) => [value]);
  };

  const renderComboList = (wrap) => {
    wrap.querySelector('.seg-pv-list')?.remove();
    const input = wrap.querySelector('input');
    const { row, field } = wrap.dataset;
    const open = draft.activeCell?.row === row && draft.activeCell?.field === field;
    input.setAttribute('aria-expanded', String(open));
    wrap.classList.toggle('is-open', open);
    if (!open) return;
    if (field !== VALUE_FIELD && !loadedPvs(field)) {
      void ensurePvs(field).then(() => { if (wrap.isConnected) renderComboList(wrap); });
    }
    const options = field === VALUE_FIELD
      ? comboOptions(row, field, input.value)
      : _rank(input.value, comboOptions(row, field, input.value), (value) => [value]);
    const listLabel = field === VALUE_FIELD ? `Values in ${column.label}` : `${cdeLabel(field)} permissible values`;
    const list = document.createElement('div');
    list.className = 'seg-pv-list';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', listLabel);
    list.innerHTML = options.length
      ? options.slice(0, MAX_LIST_OPTIONS).map((value) => `<button type="button" class="seg-pv-opt${field === VALUE_FIELD ? ' seg-pv-opt--raw' : ''}" role="option" data-seg="pick-option" data-value="${_esc(value)}">${_esc(value)}</button>`).join('')
      : '<div class="seg-pv-none">No match. Kept as typed.</div>';
    wrap.appendChild(list);
  };

  const setComboValue = (rowId, field, value) => {
    const { added, sample } = rowFor(rowId);
    if (added && field === VALUE_FIELD) added.value = value;
    else if (added) added.parts.set(field, value);
    else {
      const corrections = draft.corrections.get(sample.source_value) ?? new Map();
      corrections.set(field, value);
      draft.corrections.set(sample.source_value, corrections);
    }
  };

  const closeCombo = () => {
    if (!draft.activeCell) return;
    draft.activeCell = null;
    areaEl.querySelectorAll('.seg-fix-wrap').forEach(renderComboList);
  };

  /* ─── Rendering ───────────────────────────────────────── */
  const renderArea = () => {
    const browsing = draft.openSlot !== null;
    areaEl.className = `seg-area${browsing ? ' is-browse' : ''}`;
    if (browsing) {
      areaEl.innerHTML = browseHtml();
      renderCdeList();
    } else if (draft.phase === PHASE.CHECKING || draft.phase === PHASE.DONE) {
      areaEl.innerHTML = checkHtml();
      draft.resultsArrived = false;
    } else {
      areaEl.innerHTML = introHtml(draft.phase === PHASE.LEAVING);
    }
    if (draft.error) {
      areaEl.insertAdjacentHTML('afterbegin', `<p class="seg-error" role="alert">${_esc(draft.error)}</p>`);
    }
  };

  const renderFoot = () => {
    footEl.classList.toggle('hidden', draft.openSlot !== null);
    const reason = applyBlockedReason();
    footEl.innerHTML = `
      ${existing && onRemove ? '<button type="button" class="seg-link-btn seg-link-btn--danger" data-seg="remove" aria-label="Remove segmentation">Remove</button>' : ''}
      <span class="seg-foot-sp"></span>
      ${reason && allFilled() ? `<span class="seg-foot-reason" id="segApplyReason">${_esc(reason)}</span>` : ''}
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
    root.querySelector(`[data-seg="toggle-slot"][data-index="${index}"]`)?.focus();
  };

  /* ─── Actions ─────────────────────────────────────────── */
  const closeLists = () => {
    clearTimeout(pickTimer);
    draft.openSlot = null;
    draft.query = '';
    draft.peek = null;
    draft.valueOpen = false;
    draft.valueQuery = '';
    draft.activeCell = null;
  };

  const openSlot = (index) => {
    const wasOpen = draft.openSlot === index;
    closeLists();
    if (!wasOpen) draft.openSlot = index;
    render();
    if (wasOpen) focusSlot(index);
    else root.querySelector('.seg-cde-search')?.focus();
  };

  const pickCde = (cdeKey) => {
    const index = draft.openSlot;
    if (index === null) return;
    draft.slots[index] = cdeKey;
    draft.peek = cdeKey;
    renderSentence();
    renderCdeList();
    renderFoot();
    clearTimeout(pickTimer);
    pickTimer = setTimeout(() => {
      if (draft.openSlot !== index) return;
      closeLists();
      render();
      focusSlot(index);
    }, PICK_CLOSE_MS);
  };

  const check = async () => {
    if (!allFilled() || draft.phase === PHASE.CHECKING || draft.phase === PHASE.LEAVING) return;
    const slotsAtCheck = [...draft.slots];
    const body = {
      parts: slotsAtCheck.map((cdeKey, index) => ({ letter: LETTERS[index], cde_key: cdeKey })),
      examples: examples(),
      preferred_value: draft.value || null,
    };
    const fromIntro = draft.phase === PHASE.IDLE && !reducedMotion;
    const previous = draft.phase;
    closeLists();
    draft.fixing = false;
    draft.error = '';
    const request = runCheck(body);
    if (fromIntro) {
      draft.phase = PHASE.LEAVING;
      render();
      await _sleep(EXAMPLE_LEAVE_MS);
    }
    draft.phase = PHASE.CHECKING;
    render();
    try {
      const response = await request;
      draft.results = response.samples ?? [];
      draft.checkedSlots = slotsAtCheck;
      foldAddedIntoResults();
      draft.phase = PHASE.DONE;
      draft.resultsArrived = true;
    } catch {
      draft.error = CHECK_FAILED;
      draft.phase = previous === PHASE.DONE ? PHASE.DONE : PHASE.IDLE;
    }
    render();
  };

  const startFix = () => {
    draft.fixing = true;
    draft.checkedSlots.forEach((cdeKey) => { void ensurePvs(cdeKey); });
    render();
  };

  const addExample = () => {
    draft.added.push({ value: '', parts: new Map() });
    draft.activeCell = { row: `a${draft.added.length - 1}`, field: VALUE_FIELD };
    render();
    const wrap = areaEl.querySelector(`.seg-fix-wrap[data-row="a${draft.added.length - 1}"][data-field="${VALUE_FIELD}"]`);
    if (!wrap) return;
    renderComboList(wrap);
    wrap.querySelector('input').focus();
  };

  const apply = () => {
    if (applyBlockedReason()) return;
    const result = { spec: { parts: specParts(), examples: examples() }, preferredValue: draft.value };
    close();
    onApply(result);
  };

  const close = () => {
    if (closed) return;
    closed = true;
    clearTimeout(pickTimer);
    clearTimeout(peekTimer);
    root.remove();
    onClose?.();
  };

  const actions = {
    close,
    'toggle-slot': (el) => openSlot(Number(el.dataset.index)),
    'remove-slot': (el) => {
      if (draft.slots.length <= MIN_PARTS) return;
      draft.slots.splice(Number(el.dataset.index), 1);
      closeLists();
      render();
    },
    'add-slot': () => {
      if (draft.slots.length >= MAX_PARTS) return;
      draft.slots.push(null);
      openSlot(draft.slots.length - 1);
    },
    'toggle-value': () => {
      const wasOpen = draft.valueOpen;
      closeLists();
      draft.valueOpen = !wasOpen;
      render();
      sentEl.querySelector('.seg-value-search')?.focus();
    },
    'pick-value': (el) => {
      draft.value = el.dataset.value;
      closeLists();
      render();
      sentEl.querySelector('.seg-vchip')?.focus();
    },
    'pick-cde': (el) => pickCde(el.dataset.cde),
    check: () => { void check(); },
    'start-fix': startFix,
    'end-fix': () => {
      draft.fixing = false;
      draft.activeCell = null;
      render();
    },
    'add-example': addExample,
    'remove-example': (el) => {
      draft.added.splice(Number(el.dataset.index), 1);
      draft.activeCell = null;
      render();
    },
    'pick-option': (el) => {
      const wrap = el.closest('.seg-fix-wrap');
      const input = wrap.querySelector('input');
      input.value = el.dataset.value;
      setComboValue(wrap.dataset.row, wrap.dataset.field, el.dataset.value);
      closeCombo();
      input.focus();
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
    const actionEl = target.closest('[data-seg]');
    if (draft.activeCell && !target.closest('.seg-fix-wrap')) closeCombo();
    if (draft.openSlot !== null && !target.closest('.seg-cb') && !target.closest('[data-seg="toggle-slot"]') && !actionEl) {
      closeLists();
      render();
      return;
    }
    if (draft.valueOpen && !target.closest('.seg-vwrap')) {
      closeLists();
      render();
    }
    if (!actionEl) return;
    actions[actionEl.dataset.seg]?.(actionEl);
  });

  root.addEventListener('mouseover', (event) => {
    const option = event.target.closest('[data-seg="pick-cde"]');
    if (option) setPeek(option.dataset.cde);
  });

  root.addEventListener('focusin', (event) => {
    const option = event.target.closest('[data-seg="pick-cde"]');
    if (option) setPeek(option.dataset.cde);
    const wrap = event.target.closest('.seg-fix-wrap');
    if (!wrap || event.target.tagName !== 'INPUT') return;
    draft.activeCell = { row: wrap.dataset.row, field: wrap.dataset.field };
    areaEl.querySelectorAll('.seg-fix-wrap').forEach(renderComboList);
  });

  root.addEventListener('input', (event) => {
    const target = /** @type {HTMLInputElement} */ (event.target);
    if (target.classList.contains('seg-cde-search')) {
      draft.query = target.value;
      draft.peek = null;
      renderCdeList();
      return;
    }
    if (target.classList.contains('seg-value-search')) {
      draft.valueQuery = target.value;
      renderValueOptions();
      return;
    }
    const wrap = target.closest('.seg-fix-wrap');
    if (!wrap) return;
    setComboValue(wrap.dataset.row, wrap.dataset.field, target.value);
    draft.activeCell = { row: wrap.dataset.row, field: wrap.dataset.field };
    renderComboList(wrap);
  });

  root.addEventListener('keydown', (event) => {
    event.stopPropagation();
    if (event.key === 'Escape') {
      onEscape();
      return;
    }
    if (draft.openSlot !== null) onBrowserKey(event);
    else if (event.key === 'Enter' && /** @type {HTMLElement} */ (event.target).classList.contains('seg-value-search')) {
      /** @type {HTMLElement | null} */ (sentEl.querySelector('[data-seg="pick-value"]'))?.click();
    }
  });

  const onEscape = () => {
    if (draft.activeCell) {
      closeCombo();
      return;
    }
    if (draft.openSlot !== null || draft.valueOpen) {
      const index = draft.openSlot;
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
  render();
  focusSlot(draft.slots.findIndex((cdeKey) => !cdeKey) >= 0 ? draft.slots.findIndex((cdeKey) => !cdeKey) : 0);
  return { element: root, close };
};

/** Restored examples start as added rows; a check folds the sampled ones into its results. */
function _addedFromExamples(spec) {
  const cdeByLetter = new Map(spec.parts.map((part) => [part.letter, part.cde_key]));
  return (spec.examples ?? []).map((example) => ({
    value: example.source_value,
    parts: new Map(Object.entries(example.parts ?? {}).map(([letter, value]) => [cdeByLetter.get(letter), value])),
  }));
}
