/**
 * The segmentation draft model: how slots, check results, corrections, and
 * added rows become the check request and the saved spec.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  applyBlockedReason,
  checkBody,
  correctionIsExample,
  examples,
  freeValues,
  isStale,
  newDraft,
  specParts,
  withAddedRow,
  withAnotherSlot,
  withCell,
  withResults,
  withSlot,
  withoutSlot,
} from '../../src/stage_2_review_columns/static/segment_draft.js';

const VALUES = ['IIIA (AJCC 8)', 'IV (AJCC 7)', 'iv', 'IIB (AJCC 8)', 'I (AJCC 6)'];
const LABELS = { stage: 'Stage', system: 'System' };
const labelOf = (key) => LABELS[key] ?? key;

const sample = (value, a, b) => ({ source_value: value, parts: { A: a, B: b } });
const FIRST_SAMPLES = [sample('IIIA (AJCC 8)', 'IIIA', 'AJCC 8'), sample('IV (AJCC 7)', 'IV', 'AJCC 7'), sample('iv', 'iv', null)];
const LATER_SAMPLES = [sample('IIB (AJCC 8)', 'IIB', 'AJCC 8'), sample('I (AJCC 6)', 'I', 'AJCC 6'), sample('IIIA (AJCC 8)', 'IIIA', 'AJCC 8')];

const filledDraft = () => withSlot(withSlot(newDraft(null, VALUES), 0, 'stage'), 1, 'system');
const checked = (draft, samples) => withResults(draft, samples, draft.slots);

describe('Segmentation draft', () => {
  it('builds the check body with trimmed output names and the preferred value', () => {
    // Given a filled draft whose B label has a trailing space
    const draft = filledDraft();

    // When the check body is built
    const body = checkBody(draft, (key) => (key === 'system' ? 'System ' : labelOf(key)));

    // Then the parts carry the trimmed names, and the first value is preferred
    assert.deepEqual(body, {
      parts: [
        { letter: 'A', cde_key: 'stage', output_name: 'Stage' },
        { letter: 'B', cde_key: 'system', output_name: 'System' },
      ],
      examples: [],
      preferred_value: 'IIIA (AJCC 8)',
    });
  });

  it('gives the reason Apply is blocked', () => {
    // Given an empty draft, a filled draft, and a draft with two parts named the same once trimmed
    const empty = newDraft(null, VALUES);
    const filled = filledDraft();
    const sameName = (key) => (key === 'system' ? ' Stage' : 'Stage');

    // When the reason is asked for each
    const reasons = [applyBlockedReason(empty, labelOf), applyBlockedReason(filled, labelOf), applyBlockedReason(filled, sameName)];

    // Then only the filled draft with different names may be applied
    assert.deepEqual(reasons, ['Pick a CDE for each slot', '', 'Each part needs a different output name']);
  });

  it('marks results stale when a slot changes after a check', () => {
    // Given a checked draft
    const draft = checked(filledDraft(), FIRST_SAMPLES);
    assert.equal(isStale(draft), false);

    // When slot B changes
    const changed = withSlot(draft, 1, 'other');

    // Then the results are stale
    assert.equal(isStale(changed), true);
  });

  it('sends a correction as an example with the uncorrected parts kept', () => {
    // Given a checked draft
    const draft = checked(filledDraft(), FIRST_SAMPLES);

    // When the curator corrects the stage of "iv"
    const corrected = withCell(draft, 'r2', 'stage', 'IV');

    // Then the example has the correction, and the missing B part is left out
    assert.deepEqual(examples(corrected), [{ source_value: 'iv', parts: { A: 'IV' } }]);
  });

  it('keeps a correction when a later check samples different values', () => {
    // Given a correction on "iv"
    const draft = withCell(checked(filledDraft(), FIRST_SAMPLES), 'r2', 'stage', 'IV');

    // When the next check returns samples that do not include "iv"
    const rechecked = checked(draft, LATER_SAMPLES);

    // Then the correction survives as an added row, and is still sent as an example
    assert.deepEqual(rechecked.added.map((row) => [row.value, Object.fromEntries(row.parts)]), [
      ['iv', { stage: 'IV', system: '' }],
    ]);
    assert.deepEqual(examples(rechecked), [{ source_value: 'iv', parts: { A: 'IV' } }]);
  });

  it('moves an added row onto its result row when a check samples its value', () => {
    // Given an added row for "IIB (AJCC 8)"
    let draft = withAddedRow(checked(filledDraft(), FIRST_SAMPLES));
    draft = withCell(draft, 'a0', '__value__', 'IIB (AJCC 8)');
    draft = withCell(draft, 'a0', 'stage', 'IIB');

    // When the next check samples that value
    const rechecked = checked(draft, LATER_SAMPLES);

    // Then the row becomes that sample's correction, and the example is unchanged
    assert.deepEqual(rechecked.added, []);
    assert.deepEqual(Object.fromEntries(rechecked.corrections.get('IIB (AJCC 8)')), { stage: 'IIB', system: '' });
    assert.deepEqual(examples(draft), [{ source_value: 'IIB (AJCC 8)', parts: { A: 'IIB' } }]);
    assert.deepEqual(examples(rechecked), [{ source_value: 'IIB (AJCC 8)', parts: { A: 'IIB' } }]);
  });

  it('keeps restored examples when Edit is checked with different samples', () => {
    // Given a saved segmentation with custom output names and an explicitly empty example
    const existing = {
      spec: {
        parts: [
          { letter: 'A', cde_key: 'stage', output_name: 'Clinical Stage' },
          { letter: 'B', cde_key: 'system', output_name: 'AJCC Edition' },
        ],
        examples: [
          { source_value: 'iv', parts: {} },
          { source_value: 'I (AJCC 6)', parts: { A: 'I', B: 'AJCC 6th edition' } },
        ],
      },
      preferredValue: 'iv',
    };
    const draft = newDraft(existing, VALUES);

    // When the first check samples "iv" and a second check samples other values
    const first = checked(draft, FIRST_SAMPLES);
    const second = checked(first, LATER_SAMPLES);

    // Then checks and saving preserve the custom names and both examples
    const expected = [
      { source_value: 'iv', parts: {} },
      { source_value: 'I (AJCC 6)', parts: { A: 'I', B: 'AJCC 6th edition' } },
    ];
    assert.deepEqual(examples(draft), expected);
    assert.deepEqual(new Set(examples(first).map(JSON.stringify)), new Set(expected.map(JSON.stringify)));
    assert.deepEqual(new Set(examples(second).map(JSON.stringify)), new Set(expected.map(JSON.stringify)));
    assert.deepEqual(checkBody(draft, labelOf).parts, existing.spec.parts);
    assert.deepEqual(specParts(second, labelOf), existing.spec.parts);
  });

  it('keys example parts by the current letters after a slot is removed', () => {
    // Given three slots and an added row with parts for B and C
    let draft = withSlot(withAnotherSlot(filledDraft()), 2, 'site');
    draft = withCell(withAddedRow(draft), 'a0', '__value__', 'iv');
    draft = withCell(draft, 'a0', 'system', 'AJCC 7');
    draft = withCell(draft, 'a0', 'site', 'Lung');

    // When slot A is removed
    const removed = withoutSlot(draft, 0);

    // Then the parts move to letters A and B
    assert.deepEqual(examples(removed), [{ source_value: 'iv', parts: { A: 'AJCC 7', B: 'Lung' } }]);
  });

  it('offers an added row only values that are not sampled or used by another row', () => {
    // Given a checked draft with one added row for "IIB (AJCC 8)"
    let draft = withAddedRow(checked(filledDraft(), FIRST_SAMPLES));
    draft = withCell(draft, 'a0', '__value__', 'IIB (AJCC 8)');
    draft = withAddedRow(draft);

    // When the free values are asked for the second added row and for the first
    const forSecond = freeValues(draft, VALUES, 'a1');
    const forFirst = freeValues(draft, VALUES, 'a0');

    // Then each row may not reuse a sampled value or the other row's value
    assert.deepEqual(forSecond, ['I (AJCC 6)']);
    assert.deepEqual(forFirst, ['IIB (AJCC 8)', 'I (AJCC 6)']);
  });

  it('preserves an explicit correction to no parts when it leaves the sample', () => {
    // Given a correction that blanks the only part the segmenter found for "iv"
    const draft = withCell(checked(filledDraft(), FIRST_SAMPLES), 'r2', 'stage', '');
    const ivSample = FIRST_SAMPLES[2];

    // When the next check does not sample "iv"
    const rechecked = checked(draft, LATER_SAMPLES);

    // Then the correction is sent as an empty example before and after the new check
    assert.equal(correctionIsExample(draft, ivSample), true);
    const expected = [{ source_value: 'iv', parts: {} }];
    assert.deepEqual(examples(draft), expected);
    assert.deepEqual(rechecked.added.map((row) => [row.value, Object.fromEntries(row.parts)]), [
      ['iv', { stage: '', system: '' }],
    ]);
    assert.deepEqual(examples(rechecked), expected);
  });

  it('does not promote an untouched added row when the next check samples it', () => {
    // Given an example row where the curator only chose a source value
    const draft = withCell(withAddedRow(checked(filledDraft(), FIRST_SAMPLES)), 'a0', '__value__', 'IIB (AJCC 8)');

    // When a new check samples that value
    const rechecked = checked(draft, LATER_SAMPLES);

    // Then its result stays a sample with no curator correction
    assert.deepEqual(examples(rechecked), []);
    assert.deepEqual(rechecked.added, []);
    assert.equal(correctionIsExample(rechecked, LATER_SAMPLES[0]), false);
  });
});
