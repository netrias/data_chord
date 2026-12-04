/**
 * Stage 2 segmentation dialog: the draft a curator builds and what it sends.
 *
 * The dialog is driven through its buttons and inputs; the check request body
 * and the applied spec are the observable outputs.
 */

import { describe, it, beforeEach, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { openSegmentDialog } from '../../src/stage_2_review_columns/static/segment_dialog.js';

const CDES = [
  { key: 'clinical_tumor_stage', label: 'clinical_tumor_stage', description: 'Stage group' },
  { key: 'staging_system', label: 'staging_system', description: 'Staging manual' },
  { key: 'primary_diagnosis', label: 'primary_diagnosis', description: 'Diagnosis' },
];
const PVS = {
  clinical_tumor_stage: ['IIIA', 'IV'],
  staging_system: ['AJCC 7th edition', 'AJCC 8th edition'],
  primary_diagnosis: ['Lung Cancer'],
};
const VALUES = ['IIIA (AJCC 8)', 'IV (AJCC 7)', 'iv', 'IIB (AJCC 8)'];
const PICK_WAIT_MS = 300;

let dom;
let checkRequests;
let applied;

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const click = (element) => {
  element.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }));
};
const key = (element, name) => {
  element.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: name, bubbles: true }));
};
const type = (element, value) => {
  element.dispatchEvent(new dom.window.FocusEvent('focusin', { bubbles: true }));
  element.value = value;
  element.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
};
const slot = (letter) => $$('[data-seg="toggle-slot"]').find((el) => el.textContent.includes(letter) && el.querySelector('.seg-lt')?.textContent === letter);
const checkButton = () => $('[data-seg="check"]');

/** Fake segmenter: split on " (" and ")"; an example for a value wins. */
const runCheck = async (body) => {
  checkRequests.push(body);
  const examples = new Map(body.examples.map((example) => [example.source_value, example.parts]));
  const samples = VALUES.slice(0, 3).map((value) => {
    const pieces = value.split(/\s*[()]\s*/).filter(Boolean);
    const split = Object.fromEntries(body.parts.map((part, index) => [part.letter, pieces[index] ?? null]));
    const example = examples.get(value);
    const parts = example
      ? Object.fromEntries(body.parts.map((part) => [part.letter, example[part.letter] ?? null]))
      : split;
    return { source_value: value, parts };
  });
  return { samples };
};

const open = (existing = null, overrides = {}) => openSegmentDialog({
  column: { key: 'col_0001', label: 'tumor_stage' },
  values: VALUES,
  cdes: CDES,
  aiKeys: ['clinical_tumor_stage'],
  existing,
  loadPvs: async (cdeKey) => PVS[cdeKey],
  runCheck,
  onApply: (result) => { applied = result; },
  onRemove: () => {},
  reducedMotion: true,
  ...overrides,
});

const pick = async (letter, cdeKey) => {
  click(slot(letter));
  click($(`[data-seg="pick-cde"][data-cde="${cdeKey}"]`));
  await sleep(PICK_WAIT_MS);
};

const runAndWait = async () => {
  click(checkButton());
  await sleep(0);
  await sleep(0);
};

describe('Segmentation dialog', () => {
  beforeEach(() => {
    dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', { url: 'http://localhost' });
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.CSS = { escape: (value) => value };
    // JSDOM has no modal dialog; record the call so tests can see the dialog opened as a modal.
    dom.window.HTMLDialogElement.prototype.showModal = function showModal() {
      this.setAttribute('open', '');
      this.dataset.modal = 'true';
    };
    dom.window.HTMLDialogElement.prototype.close = function close() { this.removeAttribute('open'); };
    checkRequests = [];
    applied = null;
  });

  afterEach(() => {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.CSS;
  });

  it('keeps Check disabled until every slot has a CDE', async () => {
    // Given a new dialog with two empty slots
    open();
    assert.equal(checkButton().disabled, true);
    assert.equal(checkButton().title, 'Pick a CDE for each slot');
    assert.equal(checkButton().textContent, 'Check 3 values');

    // When the curator fills only slot A
    await pick('A', 'clinical_tumor_stage');

    // Then Check is still disabled
    assert.equal(checkButton().disabled, true);

    // When the curator fills slot B as well
    await pick('B', 'staging_system');

    // Then Check is enabled and has no reason title
    assert.equal(checkButton().disabled, false);
    assert.equal(checkButton().title, '');
  });

  it('fills the slot and closes the list when a CDE is picked', async () => {
    // Given the CDE list is open for slot A
    open();
    click(slot('A'));
    assert.ok($('.seg-cb'), 'the CDE list is open');
    assert.equal($('.seg-foot').classList.contains('hidden'), true);

    // When the curator clicks one CDE
    click($('[data-seg="pick-cde"][data-cde="clinical_tumor_stage"]'));

    // Then the row is highlighted at once, and the list closes shortly after
    assert.equal($('[data-cde="clinical_tumor_stage"]').getAttribute('aria-selected'), 'true');
    await sleep(PICK_WAIT_MS);
    assert.equal($('.seg-cb'), null);
    assert.equal($('.seg-foot').classList.contains('hidden'), false);
    assert.equal(slot('A').getAttribute('aria-label'), 'Part A: clinical_tumor_stage');
  });

  it('offers only CDEs no other slot uses', async () => {
    // Given slot A has a CDE
    open();
    await pick('A', 'clinical_tumor_stage');

    // When the curator opens slot B
    click(slot('B'));

    // Then the list leaves out slot A's CDE
    assert.deepEqual($$('[data-seg="pick-cde"]').map((el) => el.dataset.cde), ['staging_system', 'primary_diagnosis']);
  });

  it('marks the results stale when a slot changes after a check', async () => {
    // Given a checked draft
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    await runAndWait();
    assert.equal($('.seg-stale'), null);
    assert.equal(checkButton().textContent, 'Check again');
    assert.deepEqual(checkRequests[0], {
      parts: [
        { letter: 'A', cde_key: 'clinical_tumor_stage', output_name: 'clinical_tumor_stage' },
        { letter: 'B', cde_key: 'staging_system', output_name: 'staging_system' },
      ],
      examples: [],
      preferred_value: 'IIIA (AJCC 8)',
    });

    // When the curator changes slot B
    await pick('B', 'primary_diagnosis');

    // Then the results say the CDEs changed and cannot be fixed until checked again
    assert.equal($('.seg-stale').textContent, 'CDEs changed');
    assert.equal($('.seg-stage').classList.contains('is-stale'), true);
    assert.equal($('[data-seg="start-fix"]'), null);
  });

  it('shows a missing part as a dash', async () => {
    // Given a filled draft
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');

    // When the check returns a value with no B part
    await runAndWait();

    // Then that cell shows a dash
    const rows = $$('.seg-row:not(.seg-row--head)').map((row) => [...row.querySelectorAll('.seg-cell')].map((cell) => cell.textContent.trim()));
    assert.deepEqual(rows, [['IIIA', 'AJCC 8'], ['IV', 'AJCC 7'], ['iv', '—']]);
  });

  it('sends fixes and added rows as the spec examples', async () => {
    // Given a checked draft in fix mode
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    await runAndWait();
    click($('[data-seg="start-fix"]'));

    // When the curator fixes iv's stage and adds an example for another value
    type($('.seg-fix-wrap[data-row="r2"][data-field="clinical_tumor_stage"] input'), 'IV');
    click($('[data-seg="add-example"]'));
    type($('.seg-fix-wrap[data-row="a0"][data-field="__value__"] input'), 'IIB (AJCC 8)');
    type($('.seg-fix-wrap[data-row="a0"][data-field="clinical_tumor_stage"] input'), 'IIB');
    type($('.seg-fix-wrap[data-row="a0"][data-field="staging_system"] input'), 'AJCC 8th edition');
    await runAndWait();

    // Then Check again sends both as examples, with the unfixed part kept and a missing part left out
    const expected = [
      { source_value: 'iv', parts: { A: 'IV' } },
      { source_value: 'IIB (AJCC 8)', parts: { A: 'IIB', B: 'AJCC 8th edition' } },
    ];
    assert.deepEqual(checkRequests[1].examples, expected);

    // And Apply puts the same examples in the spec
    click($('[data-seg="apply"]'));
    assert.deepEqual(applied, {
      spec: {
        parts: [
          { letter: 'A', cde_key: 'clinical_tumor_stage', output_name: 'clinical_tumor_stage' },
          { letter: 'B', cde_key: 'staging_system', output_name: 'staging_system' },
        ],
        examples: expected,
      },
      preferredValue: 'IIIA (AJCC 8)',
    });
    assert.equal($('.seg-dialog'), null);
  });

  it('picks a fix from the shared fuzzy search over the CDE permissible values', async () => {
    // Given a checked draft in fix mode
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    await runAndWait();
    click($('[data-seg="start-fix"]'));
    await sleep(0);

    // When the curator types "8th" in a System cell and picks the only match
    type($('.seg-fix-wrap[data-row="r0"][data-field="staging_system"] input'), '8th');
    const options = $$('.seg-fix-wrap[data-row="r0"][data-field="staging_system"] [data-seg="pick-option"]');
    assert.deepEqual(options.map((el) => el.textContent), ['AJCC 8th edition']);
    click(options[0]);

    // Then the cell holds the PV and the row becomes an example
    assert.equal($('.seg-fix-wrap[data-row="r0"][data-field="staging_system"] input').value, 'AJCC 8th edition');
    click($('[data-seg="apply"]'));
    assert.deepEqual(applied.spec.examples, [{ source_value: 'IIIA (AJCC 8)', parts: { A: 'IIIA', B: 'AJCC 8th edition' } }]);
  });

  it('restores the slots, value, and examples on Edit', async () => {
    // Given a saved segmentation with an example and a chosen value
    const existing = {
      spec: {
        parts: [
          { letter: 'A', cde_key: 'clinical_tumor_stage', output_name: 'clinical_tumor_stage' },
          { letter: 'B', cde_key: 'staging_system', output_name: 'staging_system' },
        ],
        examples: [{ source_value: 'iv', parts: { A: 'IV' } }],
      },
      preferredValue: 'IV (AJCC 7)',
    };

    // When the curator opens it with Edit
    open(existing);

    // Then the sentence shows the saved value and slots, Remove is offered, and a check sends the example
    assert.equal($('.seg-vchip-text').textContent, '“IV (AJCC 7)”');
    assert.equal(slot('A').getAttribute('aria-label'), 'Part A: clinical_tumor_stage');
    assert.equal(slot('B').getAttribute('aria-label'), 'Part B: staging_system');
    assert.ok($('[data-seg="remove"]'));
    await runAndWait();
    assert.deepEqual(checkRequests[0].examples, [{ source_value: 'iv', parts: { A: 'IV' } }]);
    assert.equal(checkRequests[0].preferred_value, 'IV (AJCC 7)');

    // And the restored example is shown on its sample row, and Apply keeps it
    const ivRow = $$('.seg-row.is-you').map((row) => row.querySelector('.seg-cut').textContent);
    assert.deepEqual(ivRow, ['iv']);
    click($('[data-seg="apply"]'));
    assert.deepEqual(applied.spec, existing.spec);
  });

  it('blocks Apply when two parts would get the same output name', async () => {
    // Given two PV CDEs whose labels, and so output names, are the same once trimmed
    openSegmentDialog({
      column: { key: 'col_0001', label: 'tumor_stage' },
      values: VALUES,
      cdes: [
        { key: 'stage_v1', label: 'Stage', description: '' },
        { key: 'stage_v2', label: 'Stage ', description: '' },
      ],
      loadPvs: async () => [],
      runCheck,
      onApply: (result) => { applied = result; },
      reducedMotion: true,
    });

    // When the curator picks both
    await pick('A', 'stage_v1');
    await pick('B', 'stage_v2');

    // Then Apply is disabled with the reason, and clicking it applies nothing
    const applyButton = $('[data-seg="apply"]');
    assert.equal(applyButton.disabled, true);
    assert.equal(applyButton.title, 'Each part needs a different output name');
    assert.equal($('.seg-foot-reason').textContent, 'Each part needs a different output name');
    assert.equal(applied, null);
  });

  it('removes and adds slots within 2 to 6', async () => {
    // Given a new dialog with two slots
    open();
    assert.equal($$('[data-seg="remove-slot"]').length, 0);

    // When the curator adds four more slots
    for (let added = 0; added < 4; added += 1) click($('[data-seg="add-slot"]'));

    // Then there are six slots, each removable, and no way to add a seventh
    assert.equal($$('[data-seg="toggle-slot"]').length, 6);
    assert.equal($$('[data-seg="remove-slot"]').length, 6);
    assert.equal($('[data-seg="add-slot"]'), null);
  });

  it('opens as a modal dialog that a backdrop click does not close', () => {
    // Given an open dialog
    const { element } = open();
    assert.equal(element.tagName, 'DIALOG');
    assert.equal(element.dataset.modal, 'true');

    // When the curator clicks the backdrop, which targets the dialog itself
    click(element);

    // Then the dialog stays open
    assert.equal($('dialog.seg-dialog')?.hasAttribute('open'), true);

    // When the curator presses Escape with no list open
    key(element, 'Escape');

    // Then the dialog closes
    assert.equal($('dialog.seg-dialog'), null);
  });

  it('restores focus to the example value button when Escape closes its list', () => {
    // Given an open example-value picker
    const { element } = open();
    click($('.seg-vchip'));
    const search = $('.seg-value-search');
    assert.equal(document.activeElement, search);

    // When the curator closes the list with Escape
    key(search, 'Escape');

    // Then the dialog stays open and the button that opened the list gets focus
    assert.equal(element.open, true);
    assert.equal($('.seg-value-search'), null);
    assert.equal(document.activeElement, $('.seg-vchip'));
  });

  it('counts only the values the column has in the Check label', async () => {
    // Given a column with one value, and a column with none
    const first = open(null, { values: ['IIIA (AJCC 8)'] });
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    const oneValue = [checkButton().textContent, checkButton().disabled];
    first.close();
    open(null, { values: [] });
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');

    // When the labels are read
    const noValues = [checkButton().textContent, checkButton().disabled, checkButton().title];

    // Then one value says "1 value", and no values blocks Check with the reason
    assert.deepEqual(oneValue, ['Check 1 value', false]);
    assert.deepEqual(noValues, ['Check 0 values', true, 'This column has no values to check']);
  });

  it('shows an error when the check fails during the intro, and keeps the draft', async () => {
    // Given a filled draft with motion on and a check that fails at once
    let calls = 0;
    const unhandled = [];
    const onUnhandled = (reason) => unhandled.push(reason);
    process.on('unhandledRejection', onUnhandled);
    open(null, {
      reducedMotion: false,
      runCheck: () => { calls += 1; return Promise.reject(new Error('down')); },
    });
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');

    // When the curator checks, and the intro fade finishes
    click(checkButton());
    await sleep(450);
    process.off('unhandledRejection', onUnhandled);

    // Then there is one call, no unhandled rejection, an error, and Check is offered again
    assert.equal(calls, 1);
    assert.deepEqual(unhandled, []);
    assert.equal($('.seg-error').textContent, 'The check did not finish. Please try again.');
    assert.equal(checkButton().disabled, false);
    assert.equal(slot('A').getAttribute('aria-label'), 'Part A: clinical_tumor_stage');
  });

  it('moves through a fix list with the arrow keys and picks with Enter', async () => {
    // Given a checked draft in fix mode, with "AJCC" typed in the first row's System cell
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    await runAndWait();
    click($('[data-seg="start-fix"]'));
    await sleep(0);
    const input = $('.seg-fix-wrap[data-row="r0"][data-field="staging_system"] input');
    type(input, 'AJCC');
    const listId = input.getAttribute('aria-controls');
    assert.equal(document.getElementById(listId).getAttribute('role'), 'listbox');

    // When the curator presses ArrowDown twice, then Enter
    key(input, 'ArrowDown');
    key(input, 'ArrowDown');
    const active = input.getAttribute('aria-activedescendant');
    key(input, 'Enter');

    // Then the second option was active, Enter put it in the cell, and the list closed
    assert.equal(active, `${listId}-1`);
    assert.equal(input.value, 'AJCC 8th edition');
    assert.equal(document.getElementById(listId), null);
    click($('[data-seg="apply"]'));
    assert.deepEqual(applied.spec.examples, [{ source_value: 'IIIA (AJCC 8)', parts: { A: 'IIIA', B: 'AJCC 8th edition' } }]);
  });

  it('adds an example row from the + Example button', async () => {
    // Given a checked draft in fix mode
    open();
    await pick('A', 'clinical_tumor_stage');
    await pick('B', 'staging_system');
    await runAndWait();
    click($('[data-seg="start-fix"]'));

    // When the curator adds an example
    click($('[data-seg="add-example"]'));

    // Then the new row's value list offers only the value that is not sampled
    const options = $$('.seg-fix-wrap[data-row="a0"][data-field="__value__"] [data-seg="pick-option"]');
    assert.deepEqual(options.map((el) => el.textContent), ['IIB (AJCC 8)']);
  });

  it('shows a failed PV load once and does not retry it in a loop', async () => {
    // Given PVs that fail to load
    let loads = 0;
    open(null, { loadPvs: () => { loads += 1; return Promise.reject(new Error('down')); } });

    // When the curator opens slot A and the preview waits for the first CDE
    click(slot('A'));
    await sleep(PICK_WAIT_MS * 2);

    // Then the preview says the values did not load, after one request
    assert.equal($('.seg-cb-pvs').textContent.trim(), 'The permissible values did not load.');
    assert.equal(loads, 1);
  });

  it('moves the CDE preview with the arrow keys in the search box and picks with Enter', async () => {
    // Given the CDE list is open for slot A
    open();
    click(slot('A'));
    const search = $('.seg-cde-search');
    const firstId = search.getAttribute('aria-activedescendant');
    assert.equal(document.getElementById(firstId).dataset.cde, 'clinical_tumor_stage');
    assert.deepEqual($$('[data-seg="pick-cde"]').map((el) => el.getAttribute('tabindex')), ['-1', '-1', '-1']);

    // When the curator presses ArrowDown, then Enter, in the search box
    key(search, 'ArrowDown');
    const activeCde = document.getElementById(search.getAttribute('aria-activedescendant')).dataset.cde;
    key(search, 'Enter');
    await sleep(PICK_WAIT_MS);

    // Then the next CDE was active, and Enter put it in slot A
    assert.equal(activeCde, 'staging_system');
    assert.equal(slot('A').getAttribute('aria-label'), 'Part A: staging_system');
  });

  it('does not pick a CDE when Enter is pressed on Close or a slot remove button', async () => {
    // Given three slots and the CDE list open for slot A, with a CDE previewed
    open();
    click($('[data-seg="add-slot"]'));
    await sleep(PICK_WAIT_MS);
    click(slot('A'));
    assert.ok($('.seg-cde-search').getAttribute('aria-activedescendant'));

    // When Enter is pressed on Close and on slot C's remove button
    key($('[data-seg="close"]'), 'Enter');
    key($('[data-seg="remove-slot"][data-index="2"]'), 'Enter');
    await sleep(PICK_WAIT_MS);

    // Then no slot got a CDE
    assert.deepEqual(
      $$('[data-seg="toggle-slot"]').map((el) => el.getAttribute('aria-label')),
      ['Part A: no CDE chosen', 'Part B: no CDE chosen', 'Part C: no CDE chosen'],
    );
  });
});
