/**
 * The segmentation draft a curator builds in the Stage 2 dialog.
 *
 * Pure data rules, with no DOM: which CDE each slot holds, the check results,
 * the curator's corrections and added rows, and how they become the saved
 * segmentation's parts and examples. Every change returns a new draft.
 *
 * Corrections and added-row parts are keyed by CDE, not by letter, so they
 * survive a slot being removed or moved. Letters are assigned only when the
 * draft becomes a request.
 */

export const LETTERS = ['A', 'B', 'C', 'D', 'E', 'F'];
export const MIN_PARTS = 2;
export const MAX_PARTS = LETTERS.length;

/** The row id of a check result row (`r0`) or an added row (`a0`). */
export const resultRowId = (index) => `r${index}`;
export const addedRowId = (index) => `a${index}`;
/** The field of an added row's source value, beside its per-CDE parts. */
export const VALUE_FIELD = '__value__';

const _isBlank = (value) => String(value ?? '').trim() === '';

/**
 * A new draft, or one restored from a saved segmentation.
 * Restored examples start as added rows; a check moves the sampled ones onto their result rows.
 */
export const newDraft = (existing, values) => {
  if (!existing) {
    return { slots: [null, null], value: values[0] ?? '', corrections: new Map(), added: [], results: null, checkedSlots: null };
  }
  const cdeByLetter = new Map(existing.spec.parts.map((part) => [part.letter, part.cde_key]));
  return {
    slots: existing.spec.parts.map((part) => part.cde_key),
    value: existing.preferredValue ?? values[0] ?? '',
    corrections: new Map(),
    added: (existing.spec.examples ?? []).map((example) => ({
      value: example.source_value,
      parts: new Map(Object.entries(example.parts ?? {}).map(([letter, value]) => [cdeByLetter.get(letter), value])),
    })),
    results: null,
    checkedSlots: null,
  };
};

export const allFilled = (draft) => draft.slots.length >= MIN_PARTS && draft.slots.every(Boolean);

export const hasResults = (draft) => draft.results !== null;

/** The slots changed since the last check, so its results no longer match. */
export const isStale = (draft) => hasResults(draft) && draft.checkedSlots.join('\n') !== draft.slots.join('\n');

/** A sample's part for one CDE, by its letter at check time; null when the segmenter found none. */
export const resultPart = (draft, sample, cdeKey) => {
  const index = draft.checkedSlots.indexOf(cdeKey);
  return index >= 0 ? sample.parts[LETTERS[index]] ?? null : null;
};

export const specParts = (draft, labelOf) => draft.slots.map((cdeKey, index) => ({
  letter: LETTERS[index], cde_key: cdeKey, output_name: labelOf(cdeKey).trim(),
}));

/** Output names follow the save path's rule (`clean_output_name`): trimmed, and different for each part. */
export const applyBlockedReason = (draft, labelOf) => {
  if (!allFilled(draft)) return 'Pick a CDE for each slot';
  const names = specParts(draft, labelOf).map((part) => part.output_name);
  return new Set(names).size === names.length ? '' : 'Each part needs a different output name';
};

/** A result row's parts with the curator's corrections on top, keyed by CDE. */
const _correctedParts = (draft, sample) => {
  const merged = new Map(draft.checkedSlots.map((cdeKey) => [cdeKey, resultPart(draft, sample, cdeKey) ?? '']));
  for (const [cdeKey, value] of draft.corrections.get(sample.source_value) ?? []) merged.set(cdeKey, value);
  return merged;
};

/** Parts keyed by the current letters; a blank part means the value has no such part. */
export const letteredParts = (draft, partsByCde) => {
  const parts = {};
  for (const [cdeKey, value] of partsByCde) {
    const index = draft.slots.indexOf(cdeKey);
    if (index >= 0 && !_isBlank(value)) parts[LETTERS[index]] = value;
  }
  return parts;
};

/**
 * A row's parts as an example, or null when every part is blank.
 * One rule for corrected and added rows: an example needs at least one part.
 */
export const exampleParts = (draft, partsByCde) => {
  const parts = letteredParts(draft, partsByCde);
  return Object.keys(parts).length ? parts : null;
};

/** The result row's corrections make it an example for the next check. */
export const correctionIsExample = (draft, sample) => (
  draft.corrections.has(sample.source_value) && exampleParts(draft, _correctedParts(draft, sample)) !== null
);

/** Corrected result rows and added rows, as the spec's examples. A later row for the same value wins. */
export const examples = (draft) => {
  const byValue = new Map();
  for (const sample of draft.results ?? []) {
    if (!draft.corrections.has(sample.source_value)) continue;
    const parts = exampleParts(draft, _correctedParts(draft, sample));
    if (parts) byValue.set(sample.source_value, parts);
  }
  for (const row of draft.added) {
    if (_isBlank(row.value)) continue;
    const parts = exampleParts(draft, row.parts);
    if (parts) byValue.set(row.value, parts);
  }
  return [...byValue].map(([sourceValue, parts]) => ({ source_value: sourceValue, parts }));
};

export const checkBody = (draft, labelOf) => ({
  parts: specParts(draft, labelOf),
  examples: examples(draft),
  preferred_value: draft.value || null,
});

/**
 * Take new check results without losing any example.
 *
 * A corrected row whose value is no longer sampled becomes an added row, and an
 * added row whose value is now sampled becomes that row's correction.
 */
export const withResults = (draft, samples, checkedSlots) => {
  const sampled = new Set(samples.map((sample) => sample.source_value));
  const unsampledCorrections = (draft.results ?? [])
    .filter((sample) => draft.corrections.has(sample.source_value) && !sampled.has(sample.source_value))
    .map((sample) => ({ value: sample.source_value, parts: _correctedParts(draft, sample) }));
  const keptCorrections = [...draft.corrections].filter(([value]) => sampled.has(value));
  const rows = [...draft.added, ...unsampledCorrections];
  const corrections = new Map(keptCorrections);
  for (const row of rows.filter((added) => sampled.has(added.value))) {
    corrections.set(row.value, new Map(checkedSlots.map((cdeKey) => [cdeKey, row.parts.get(cdeKey) ?? ''])));
  }
  return {
    ...draft,
    results: samples,
    checkedSlots: [...checkedSlots],
    corrections,
    added: rows.filter((added) => !sampled.has(added.value)),
  };
};

/** Set one cell: an added row's value or part, or a correction on a result row. */
export const withCell = (draft, rowId, field, value) => {
  const index = Number(rowId.slice(1));
  if (rowId.startsWith('a')) {
    const added = draft.added.map((row, rowIndex) => {
      if (rowIndex !== index) return row;
      if (field === VALUE_FIELD) return { ...row, value };
      return { ...row, parts: new Map(row.parts).set(field, value) };
    });
    return { ...draft, added };
  }
  const sourceValue = draft.results[index].source_value;
  const corrections = new Map(draft.corrections);
  corrections.set(sourceValue, new Map(corrections.get(sourceValue) ?? []).set(field, value));
  return { ...draft, corrections };
};

export const withAddedRow = (draft) => ({ ...draft, added: [...draft.added, { value: '', parts: new Map() }] });

export const withoutAddedRow = (draft, index) => ({ ...draft, added: draft.added.filter((_, rowIndex) => rowIndex !== index) });

export const withSlot = (draft, index, cdeKey) => ({
  ...draft, slots: draft.slots.map((slot, slotIndex) => (slotIndex === index ? cdeKey : slot)),
});

export const withAnotherSlot = (draft) => (
  draft.slots.length >= MAX_PARTS ? draft : { ...draft, slots: [...draft.slots, null] }
);

export const withoutSlot = (draft, index) => (
  draft.slots.length <= MIN_PARTS ? draft : { ...draft, slots: draft.slots.filter((_, slotIndex) => slotIndex !== index) }
);

export const withValue = (draft, value) => ({ ...draft, value });

/** The values an added row may still pick: not sampled and not used by another added row. */
export const freeValues = (draft, values, rowId) => {
  const taken = new Set([
    ...(draft.results ?? []).map((sample) => sample.source_value),
    ...draft.added.filter((_, index) => addedRowId(index) !== rowId).map((row) => row.value),
  ]);
  return values.filter((value) => !taken.has(value));
};
