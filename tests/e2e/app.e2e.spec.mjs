import { fulfillReview, reviewParts } from './utils.mjs';
import { test, expect } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { e2eEnv } from './runtime-env.mjs';

import {
  AGENT_FILE_INPUT,
  fileFixture,
  getFileIdFromUrl,
  uploadAndAnalyze,
  uploadAndAnalyzeReal,
  uploadAndAnalyzeSheet,
  clickHarmonize,
  mockColumnDetail,
  mockAnalyze,
  mockDataModels,
  mockDataModelsWithVersionCount,
  mockHarmonizeSuccess,
  mockHarmonizeFailure,
  seedHarmonization,
  STAGE_THREE_FILE_ID,
  stageThreeColumn,
  mockCompletedStageThreeJob,
  parseDownloadedCsv,
  parseDownloadedCsvTable,
  parseDownloadedTabular,
  createWorkbookFixture,
  parseDownloadedWorkbook,
} from './utils.mjs';

const waitForReviewRows = async (page) => {
  await page.waitForFunction(() => {
    const selectors = ['.column-mode-grid', '.row-mode-wrapper', '.review-empty'];
    return selectors.some((selector) => {
      const el = document.querySelector(selector);
      if (!el) return false;
      const style = window.getComputedStyle(el);
      return style.visibility !== 'hidden' && style.display !== 'none' && el.getClientRects().length > 0;
    });
  });
};

const downloadCsvRows = async (page, fileId) => {
  const response = await page.request.post('/stage-5/download', { data: { file_id: fileId } });
  expect(response.ok()).toBeTruthy();
  return parseDownloadedCsv(response);
};

const downloadTsvRows = async (page, fileId) => {
  const response = await page.request.post('/stage-5/download', { data: { file_id: fileId } });
  expect(response.ok()).toBeTruthy();
  return parseDownloadedTabular(response, '.tsv', '\t');
};

const downloadWorkbookRows = async (page, fileId, sheetName) => {
  const response = await page.request.post('/stage-5/download', { data: { file_id: fileId } });
  expect(response.ok()).toBeTruthy();
  return parseDownloadedWorkbook(response, sheetName);
};

const _stage2Column = (key, header = key, overrides = {}) => ({
  column_name: header,
  column_key: key,
  source_index: Number.parseInt(key.slice(4), 10),
  header,
  inferred_type: 'text',
  has_non_empty_values: true,
  confidence_bucket: 'high',
  confidence_score: 0.9,
  ...overrides,
});

const _stage2Cde = (key, type) => ({
  cde_id: key.length,
  cde_key: key,
  label: key,
  description: `${key} description`,
  cde_type: type,
});

const _stage2HarnessHtml = (cdeCatalog) => `
<!DOCTYPE html>
<html lang="en">
  <head><meta charset="utf-8" /><title>Stage 2 Harness</title></head>
  <body>
    <nav class="progress-tracker">
      <ol>
        <li class="step" data-stage="upload" data-url="/stage-1"></li>
        <li class="step" data-stage="mapping" data-url="/stage-2"></li>
        <li class="step" data-stage="harmonize" data-url="/stage-3"></li>
      </ol>
      <button id="harmonizeButton" disabled><span class="btn-3d-front">Harmonize →</span></button>
      <div id="stepInstruction"><p class="step-instruction-text"></p><span class="step-instruction-tooltip"></span></div>
    </nav>
    <main>
      <aside class="filter-sidebar hidden" id="filterSidebar"></aside>
      <div id="sourceFilter"></div>
      <input id="colSearch" aria-label="Filter source columns" />
      <span id="columnSearchStatus" role="status" aria-live="polite"></span>
      <div class="mapping-list-head">
        <button id="columnSortBtn" type="button"><span>Your column</span><span class="mapping-list-head-sort-arrow"></span></button>
        <div></div>
        <button id="targetSortBtn" type="button"><span>Target common data element</span><span class="mapping-list-head-sort-arrow"></span></button>
        <button id="valueFitSortBtn" type="button"><span>Value fit</span><span class="mapping-list-head-sort-arrow"></span></button>
        <div></div>
      </div>
      <div id="mappingRows"></div>
      <div id="mappingEmptyState" class="hidden"></div>
      <p id="harmonizeError" class="hidden" role="alert"></p>
    </main>
    <div class="takeover hidden" id="takeover">
      <div class="takeover-backdrop" data-action="close-takeover"></div>
      <div class="takeover-card" id="takeoverCard"></div>
    </div>
    <script>
      window.stageTwoConfig = {
        analyzeEndpoint: "/stage-1/analyze",
        columnDetailBase: "/stage-2/column-detail",
        dataModelKey: "gc",
        externalVersionNumber: "11.0.4",
        cdeCatalog: ${JSON.stringify(cdeCatalog)},
        noMappingLabel: "No Mapping",
        stageThreeUrl: "/stage-3",
        harmonizeEndpoint: "/stage-3/harmonize"
      };
    </script>
    <script type="module" src="/assets/stage-2/stage_2_mappings.js"></script>
  </body>
</html>
`;

const _openStage2SearchHarness = async (page) => {
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'search.csv',
    external_version_number: '11.0.4',
    total_rows: 5,
    columns: [
      _stage2Column('col_0000', 'diagnosis_primary'),
      _stage2Column('col_0001', 'diagnosis_secondary'),
      _stage2Column('col_0002', 'treatment'),
    ],
    cde_targets: {
      col_0000: [{ target: 'primary_diagnosis', similarity: 0.95 }],
      col_0001: [{ target: 'secondary_diagnosis', similarity: 0.92 }],
      col_0002: [{ target: 'treatment_type', similarity: 0.9 }],
    },
    column_summaries: {
      col_0000: { value_overlap_ratio: 0.8 },
      col_0001: { value_overlap_ratio: 0.7 },
      col_0002: { value_overlap_ratio: 0.6 },
    },
    manual_overrides: {},
    manifest: { column_mappings: {} },
  };
  const cdeCatalog = [
    {
      cde_id: 101,
      cde_key: 'primary_diagnosis',
      label: 'Primary Diagnosis',
      description: 'Primary cancer diagnosis',
      cde_type: 'pv',
    },
    {
      cde_id: 102,
      cde_key: 'secondary_diagnosis',
      label: 'Secondary Diagnosis',
      description: 'Secondary cancer diagnosis',
      cde_type: 'pv',
    },
    {
      cde_id: 103,
      cde_key: 'treatment_type',
      label: 'Treatment Type',
      description: 'Type of treatment',
      cde_type: 'pv',
    },
  ];

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  await page.route('**/stage-2/column-detail/**', async (route) => {
    const columnKey = decodeURIComponent(new URL(route.request().url()).pathname.split('/').at(-1) ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        column_key: columnKey,
        profile: {
          column_key: columnKey,
          total_rows: 5,
          distinct_values: [{ value: 'Lung Cancer', count: 5 }],
          null_count: 0,
          total_distinct: 1,
          null_pct: 0,
          is_all_unique: false,
        },
        match_counts: {
          primary_diagnosis: 5,
          secondary_diagnosis: 3,
          treatment_type: 0,
        },
        overlap_by_cde: {
          primary_diagnosis: 1,
          secondary_diagnosis: 0.6,
          treatment_type: 0,
        },
        cde_types: {
          primary_diagnosis: 'pv',
          secondary_diagnosis: 'pv',
          treatment_type: 'pv',
        },
        selected_pvs: ['Lung Cancer'],
      }),
    });
  });

  await page.goto(
    '/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4',
  );
};

test('no-recommendation card warns when its displayed source value is not permissible', async ({ page }, testInfo) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const longOriginal = 'Lung Cancer With A Very Long Descriptor That Wraps Across Several Lines On Narrow Cards';
  const wrappedValues = [
    'Adenocarcinoma, Metastatic NOS',
    'Glioma, Malignant, Diffuse Pediatric-Type High-Grade Glioma, H3-Wildtype And IDH-Wildtype, High-Grade Glioma',
  ];
  let savedOverrides = null;
  await page.route('**/stage-4/rows', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        columns: [{
          columnKey: 'col_0000',
          columnLabel: 'diagnosis',
          targetCdeKey: 'primary_diagnosis',
          targetCdeLabel: 'primary_diagnosis',
          outputColumnIndex: 0,
          termCount: 2,
          termsWithChanges: 0,
          transformations: [
            {
              originalValue: 'adamantinoma',
              harmonizedValue: null,
              matchFidelity: 'none',
              isChanged: false,
              recommendationType: 'no_recommendation',
              isPVConformant: false,
              pvSetAvailable: true,
              topSuggestions: [],
              rowIndices: [8692],
              manualOverride: null,
            },
            {
              originalValue: longOriginal,
              harmonizedValue: null,
              matchFidelity: 'none',
              isChanged: false,
              recommendationType: 'no_recommendation',
              isPVConformant: true,
              pvSetAvailable: true,
              topSuggestions: [],
              rowIndices: [8693],
              manualOverride: null,
            },
          ],
        }],
        columnPVs: { col_0000: ['Carcinoma NOS', longOriginal, ...wrappedValues] },
        totalOriginalRows: 10000,
        reviewState: null,
      }),
    });
  });
  await page.route('**/stage-4/overrides', async (route) => {
    savedOverrides = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      headers: { ETag: '"test-version"' },
      body: JSON.stringify({ file_id: fileId, updated_at: '2026-08-14T00:00:00Z' }),
    });
  });

  // Given: Stage 4 receives no recommendation and the source is outside the target PV set
  await page.goto(`/stage-4?file_id=${fileId}`);

  // When: the browser renders the review card
  await waitForReviewRows(page);
  const cards = page.locator('.row-cell.no-recommendation');
  const rejectedCard = cards.filter({ has: page.locator('.original-context-value', { hasText: 'adamantinoma' }) });
  const permittedCard = cards.filter({ has: page.locator('.original-context-value', { hasText: longOriginal }) });
  const diagnosisTab = page.locator('.batch-progress-item.column-pill');

  // Then: each displayed source has one clear conformance state and no question marker
  await expect(cards).toHaveCount(2);
  await expect(diagnosisTab).toHaveAttribute('aria-label', /values not in the approved list/);
  await expect(diagnosisTab.locator('.tab-review-warning')).toBeVisible();
  await expect(rejectedCard.locator('.pv-combobox-link')).toHaveText('adamantinoma');
  await expect(rejectedCard.locator('.pv-warning-icon')).toBeVisible();
  await expect(rejectedCard.locator('.card-result-note')).toHaveText('No match found. Source value kept. Choose an approved value.');
  await expect(rejectedCard.getByRole('button', { name: 'Restore original value' })).toBeDisabled();
  await expect(rejectedCard.locator('.card-column-title')).toHaveCount(0);
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);

  // Then: AI quality is in the header, while approval sits beside the editable value.
  await expect(rejectedCard.locator('.card-header-row .fidelity-indicator')).toBeVisible();
  await expect(rejectedCard.locator('.card-header-row .entry-row-label')).toBeVisible();
  await expect(rejectedCard.locator('.card-body .card-value-status .pv-warning-icon')).toBeVisible();
  await expect(rejectedCard.locator('.card-body .pv-combobox-link')).toHaveText('adamantinoma');
  await expect(rejectedCard.locator('.card-footer .original-context-value')).toHaveText('adamantinoma');
  await expect(rejectedCard.locator('.card-footer .revert-btn')).toBeDisabled();
  await expect(rejectedCard.locator('.target-value-label')).toHaveCount(0);
  const cardGeometry = await rejectedCard.evaluate((card) => {
    const body = card.querySelector('.card-body').getBoundingClientRect();
    const rail = card.querySelector('.card-value-status').getBoundingClientRect();
    const value = card.querySelector('.target-value-wrapper').getBoundingClientRect();
    return { railHeight: rail.height, bodyHeight: body.height, railRight: rail.right, valueLeft: value.left };
  });
  expect(cardGeometry.railHeight).toBeCloseTo(cardGeometry.bodyHeight, 0);
  expect(cardGeometry.railRight).toBeLessThanOrEqual(cardGeometry.valueLeft);
  const valueComparison = await permittedCard.evaluate((card) => {
    const current = card.querySelector('.pv-combobox-link');
    const original = card.querySelector('.original-context-value');
    const currentStyle = getComputedStyle(current);
    const originalStyle = getComputedStyle(original);
    return {
      horizontalOffset: Math.abs(current.getBoundingClientRect().left - original.getBoundingClientRect().left),
      currentFont: [currentStyle.fontFamily, currentStyle.fontSize, currentStyle.lineHeight],
      originalFont: [originalStyle.fontFamily, originalStyle.fontSize, originalStyle.lineHeight],
      currentWeight: currentStyle.fontWeight,
      originalWeight: originalStyle.fontWeight,
      originalColor: originalStyle.color,
      originalHeight: original.clientHeight,
      originalContentHeight: original.scrollHeight,
    };
  });
  expect(valueComparison.horizontalOffset).toBeLessThan(2);
  expect(valueComparison.originalFont).toEqual(valueComparison.currentFont);
  expect(valueComparison.currentWeight).toBe('600');
  expect(valueComparison.originalWeight).toBe('500');
  expect(valueComparison.originalColor).toBe('rgb(71, 85, 105)');
  expect(valueComparison.originalContentHeight).toBeLessThanOrEqual(valueComparison.originalHeight + 1);
  const borderWidth = async () => rejectedCard.evaluate((card) => Number.parseFloat(getComputedStyle(card).borderLeftWidth));
  expect(await borderWidth()).toBeGreaterThanOrEqual(4);
  expect(await permittedCard.evaluate((card) => Number.parseFloat(getComputedStyle(card).borderLeftWidth)))
    .toBeLessThan(4);

  // When: the reviewer focuses the status icon.
  await rejectedCard.locator('.pv-warning-icon').focus();
  // Then: its explanation appears without opening the editor.
  await expect(page.getByRole('tooltip')).toHaveText('The current value is not in the approved list.');
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(page.getByRole('tooltip')).toHaveCount(0);
  await expect(rejectedCard.locator('.pv-conformant-icon')).toBeHidden();
  await expect(permittedCard.locator('.pv-warning-icon')).toBeHidden();
  await expect(permittedCard.locator('.pv-conformant-icon')).toBeVisible();
  // When: the reviewer hovers over the approved-value mark.
  await permittedCard.locator('.pv-conformant-icon').hover();
  // Then: it explains the status without acting like the value editor.
  await expect(page.getByRole('tooltip')).toHaveText('The current value is in the approved list.');
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);
  await page.mouse.move(0, 0);
  await permittedCard.locator('.pv-conformant-icon').focus();
  await expect(page.getByRole('tooltip')).toHaveText('The current value is in the approved list.');
  expect(await permittedCard.locator('.pv-conformant-icon').evaluate((icon) => getComputedStyle(icon).cursor)).toBe('help');
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);
  await page.keyboard.press('Escape');
  for (const card of await cards.all()) {
    const markerContent = await card.evaluate((element) => getComputedStyle(element, '::after').content);
    expect(markerContent).toBe('none');
  }

  // When: the reviewer replaces the rejected source with a permitted value
  const saveResponse = page.waitForResponse(
    (response) => response.request().method() === 'POST' && response.url().endsWith('/stage-4/overrides'),
  );
  await rejectedCard.locator('.original-context-value').click();
  await expect(page.locator('.pv-selection-current')).toHaveText('adamantinoma');
  await page.locator('.pv-selection-option[data-value="Carcinoma NOS"]').click();
  await saveResponse;

  // Then: the card becomes conformant, stays a no-recommendation card, and saves the override
  await expect(rejectedCard.locator('.pv-warning-icon')).toBeHidden();
  await expect(rejectedCard.locator('.pv-conformant-icon')).toBeVisible();
  await expect(diagnosisTab.locator('.tab-review-warning')).toHaveCount(0);
  await expect(rejectedCard).toHaveClass(/no-recommendation/);
  expect(await borderWidth()).toBeLessThan(4);
  expect(savedOverrides.overrides['8692'].col_0000.human_value).toBe('Carcinoma NOS');
  await expect(rejectedCard.locator('.card-result-note')).toHaveText('You changed the output.');
  await expect(rejectedCard.getByRole('button', { name: 'Restore original value' })).toBeEnabled();

  // When: the reviewer restores the source through the visible action.
  await rejectedCard.getByRole('button', { name: 'Restore original value' }).click();

  // Then: the source and its warning return, with the correct no-match explanation.
  await expect(rejectedCard.locator('.pv-combobox-link')).toHaveText('adamantinoma');
  await expect(rejectedCard.locator('.pv-warning-icon')).toBeVisible();
  await expect(diagnosisTab.locator('.tab-review-warning')).toBeVisible();
  expect(await borderWidth()).toBeGreaterThanOrEqual(4);
  await expect(rejectedCard.locator('.card-result-note')).toHaveText('No match found. Source value kept. Choose an approved value.');
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);

  // When: the reviewer uses the keyboard to open value editing.
  await rejectedCard.locator('.pv-combobox-link').focus();
  await page.keyboard.press('Enter');
  // Then: the existing editor opens for this card.
  await expect(page.locator('.pv-selection-current')).toHaveText('adamantinoma');
  await page.keyboard.press('Escape');

  // When: the layout is viewed at desktop and phone widths.
  for (const width of [968, 390]) {
    await page.setViewportSize({ width, height: 921 });
    await rejectedCard.scrollIntoViewIfNeeded();
    // Then: the card fits the viewport and its controls remain visible.
    const bounds = await rejectedCard.boundingBox();
    expect(bounds.x).toBeGreaterThanOrEqual(0);
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(width);
    const alignedSource = await permittedCard.evaluate((card) => ({
      currentLeft: card.querySelector('.pv-combobox-link').getBoundingClientRect().left,
      originalLeft: card.querySelector('.original-context-value').getBoundingClientRect().left,
      originalHeight: card.querySelector('.original-context-value').clientHeight,
      originalContentHeight: card.querySelector('.original-context-value').scrollHeight,
    }));
    expect(Math.abs(alignedSource.currentLeft - alignedSource.originalLeft)).toBeLessThan(2);
    expect(alignedSource.originalContentHeight).toBeLessThanOrEqual(alignedSource.originalHeight + 1);
    await expect(rejectedCard.locator('.fidelity-indicator')).toBeVisible();
    await rejectedCard.locator('.pv-warning-icon').focus();
    await rejectedCard.locator('.fidelity-indicator').focus();
    await expect(rejectedCard.locator('.fidelity-indicator')).toHaveAccessibleDescription(/original AI result, not later edits/);
    const tooltipBounds = await page.getByRole('tooltip').boundingBox();
    expect(tooltipBounds.x).toBeGreaterThanOrEqual(0);
    expect(tooltipBounds.x + tooltipBounds.width).toBeLessThanOrEqual(width);
    await page.keyboard.press('Escape');
    await page.mouse.move(0, 0);
    await page.screenshot({ path: testInfo.outputPath(`review-cards-${width}.png`) });
  }

  // Given: the card is shown at the reported width, with long approved values.
  await page.setViewportSize({ width: 968, height: 921 });
  for (const value of wrappedValues) {
    // When: the reviewer selects a value that wraps across several lines.
    await rejectedCard.locator('.pv-combobox-link').click();
    await page.getByRole('searchbox', { name: 'Search permissible values' }).fill(value);
    await page.locator('.pv-selection-option').filter({ hasText: value }).click();
    // Then: all lines fit, without the rounded mask that clipped the first letters.
    const link = rejectedCard.locator('.pv-combobox-link');
    await expect(link).toHaveText(value);
    const dimensions = await link.evaluate((element) => ({
      height: element.clientHeight,
      contentHeight: element.scrollHeight,
      lineHeight: Number.parseFloat(getComputedStyle(element).lineHeight),
      radius: getComputedStyle(element).borderRadius,
    }));
    expect(dimensions.height).toBeGreaterThan(dimensions.lineHeight);
    expect(dimensions.contentHeight).toBeLessThanOrEqual(dimensions.height + 1);
    expect(dimensions.radius).toBe('0px');
  }
  await rejectedCard.screenshot({ path: testInfo.outputPath('wrapped-value.png') });
});

test('column tabs flag only batches with values outside the approved list', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const approved = Array.from({ length: 16 }, (_, index) => `Approved ${index + 1}`);
  const transformation = (value, rowIndex, pvSetAvailable = true) => ({
    originalValue: value,
    harmonizedValue: null,
    matchFidelity: 'none',
    isChanged: false,
    recommendationType: 'no_recommendation',
    isPVConformant: pvSetAvailable && value !== 'Needs correction',
    pvSetAvailable,
    topSuggestions: [],
    rowIndices: [rowIndex],
    manualOverride: null,
  });
  const column = (key, label, index, transformations) => ({
    columnKey: key,
    columnLabel: label,
    targetCdeKey: label,
    targetCdeLabel: label,
    outputColumnIndex: index,
    termCount: transformations.length,
    termsWithChanges: 0,
    transformations,
  });

  // Given: an unapproved value is in the second diagnosis batch, while
  // another column is approved and a third has no approved list.
  await page.route('**/stage-4/rows', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        columns: [
          column('col_0000', 'diagnosis', 0, [
            ...approved.map((value, index) => transformation(value, index + 1)),
            transformation('Needs correction', 17),
          ]),
          column('col_0001', 'sample_type', 1, [transformation('Known type', 18)]),
          column('col_0002', 'notes', 2, [transformation('Free text', 19, false)]),
        ],
        columnPVs: { col_0000: approved, col_0001: ['Known type'] },
        totalOriginalRows: 19,
        reviewState: null,
      }),
    });
  });

  // When: the reviewer opens the first diagnosis batch.
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);

  // Then: only the second diagnosis tab has the warning, even before it is opened.
  const tabs = page.locator('.batch-progress-item.column-pill');
  await expect(tabs).toHaveCount(4);
  await expect(tabs).toContainText(['diagnosis (1/2)', 'diagnosis (2/2)', 'sample_type', 'notes']);
  await expect(tabs.nth(0).locator('.tab-review-warning')).toHaveCount(0);
  await expect(tabs.nth(1).locator('.tab-review-warning')).toBeVisible();
  await expect(tabs.nth(1)).toHaveAttribute('aria-label', /values not in the approved list/);
  await expect(tabs.nth(2).locator('.tab-review-warning')).toHaveCount(0);
  await expect(tabs.nth(3).locator('.tab-review-warning')).toHaveCount(0);

  // When: the reviewer opens the marked batch.
  await tabs.nth(1).click();
  // Then: its card shows the same unapproved-value condition.
  await expect(page.locator('.row-cell.is-nonconformant')).toHaveCount(1);
  await expect(page.locator('.pv-warning-icon')).toBeVisible();
});

test('Stage 4 shows large square marks for AI match quality', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const matchCases = [
    { fidelity: 'strong', original: 'Ductal carcinoma, NOS', current: 'Ductal Carcinoma NOS' },
    { fidelity: 'partial', original: 'Unclassified tumor, malignant', current: 'Malignant Tumor' },
    { fidelity: 'approximate', original: 'Adenocarcinoma, metastatic, NOS', current: 'Adenocarcinoma, Metastatic NOS' },
    { fidelity: 'none', original: 'adamantinoma', current: null },
    { fidelity: 'strong', original: 'Carcinoma, NOS', current: 'Carcinoma NOS' },
  ];

  // Given: Stage 4 has one result at each match-quality level.
  await page.route('**/stage-4/rows', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        columns: [{
          columnKey: 'col_0000',
          columnLabel: 'diagnosis',
          targetCdeKey: 'primary_diagnosis',
          targetCdeLabel: 'primary_diagnosis',
          outputColumnIndex: 0,
          termCount: 5,
          termsWithChanges: 4,
          transformations: matchCases.map((entry, index) => ({
            originalValue: entry.original,
            harmonizedValue: entry.current,
            matchFidelity: entry.fidelity,
            isChanged: entry.current !== null,
            recommendationType: entry.current === null ? 'no_recommendation' : 'ai_changed',
            isPVConformant: entry.current !== null,
            pvSetAvailable: true,
            topSuggestions: [],
            rowIndices: [index],
            manualOverride: null,
          })),
        }],
        columnPVs: { col_0000: matchCases.map((entry) => entry.current).filter(Boolean) },
        totalOriginalRows: 5,
        reviewState: { review_state: { column_mode: { batch_size: 5 } } },
      }),
    });
  });

  // When: the reviewer opens the cards at desktop and phone widths.
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const cards = page.locator('.column-mode-grid .row-cell');
  await expect(cards).toHaveCount(5);
  for (const width of [1600, 1300, 1120, 900, 650, 390, 320]) {
    await page.setViewportSize({ width, height: 921 });

    // Then: the selected grid size is a cap, and every card keeps usable text width.
    const gridGeometry = await page.locator('.column-mode-grid').evaluate((grid) => {
      const bounds = grid.getBoundingClientRect();
      const cardBounds = [...grid.querySelectorAll('.row-cell')].map((card) => card.getBoundingClientRect());
      return {
        columns: cardBounds.filter((card) => Math.abs(card.top - cardBounds[0].top) < 1).length,
        minCardWidth: Math.min(...cardBounds.map((card) => card.width)),
        gridWidth: bounds.width,
        rightEdge: Math.max(...cardBounds.map((card) => card.right)),
        gridRight: bounds.right,
      };
    });
    expect(gridGeometry.minCardWidth).toBeGreaterThanOrEqual(Math.min(260, gridGeometry.gridWidth) - 0.5);
    expect(gridGeometry.rightEdge).toBeLessThanOrEqual(gridGeometry.gridRight + 1);
    expect(gridGeometry.columns).toBeLessThanOrEqual(5);
    if (width === 1600) expect(gridGeometry.columns).toBe(5);
    if (width <= 390) expect(gridGeometry.columns).toBe(1);

    // Then: filled square count encodes quality; no match keeps its distinct minus icon.
    for (const [index, entry] of matchCases.entries()) {
      const icon = cards.nth(index).locator('.fidelity-indicator');
      await expect(icon).toHaveAttribute('aria-label', `${entry.fidelity} AI match`);
      if (entry.fidelity === 'none') {
        await expect(icon.locator('svg circle')).toHaveCount(1);
        await expect(icon.locator('svg rect')).toHaveCount(0);
        continue;
      }
      const buttonWidth = await icon.evaluate((element) => element.getBoundingClientRect().width);
      expect(buttonWidth).toBeGreaterThanOrEqual(65);
      const squares = await icon.locator('svg rect').evaluateAll((elements) => elements.map((element) => ({
        left: element.getBoundingClientRect().left,
        right: element.getBoundingClientRect().right,
        width: element.getBoundingClientRect().width,
        height: element.getBoundingClientRect().height,
        opacity: Number.parseFloat(getComputedStyle(element).opacity),
      })));
      expect(squares).toHaveLength(3);
      const filledSquares = { strong: 3, partial: 2, approximate: 1 }[entry.fidelity];
      expect(squares.map((square) => square.opacity)).toEqual(
        [0, 1, 2].map((squareIndex) => squareIndex < filledSquares ? 1 : 0.2),
      );
      for (const square of squares) {
        expect(square.width).toBeGreaterThanOrEqual(11.5);
        expect(square.height).toBeGreaterThanOrEqual(11.5);
      }
      expect(squares[1].left - squares[0].right).toBeGreaterThanOrEqual(5.5);
      expect(squares[2].left - squares[1].right).toBeGreaterThanOrEqual(5.5);
    }
    if (width === 1120) {
      const originalComparison = await cards.nth(2).evaluate((card) => {
        const current = card.querySelector('.pv-combobox-link');
        const original = card.querySelector('.original-context-value');
        const restore = card.querySelector('.restore-control');
        const firstWord = 'Adenocarcinoma';
        const range = document.createRange();
        range.setStart(original.firstChild, 0);
        range.setEnd(original.firstChild, firstWord.length);
        return {
          offset: Math.abs(current.getBoundingClientRect().left - original.getBoundingClientRect().left),
          restoreRight: restore.getBoundingClientRect().right,
          originalLeft: original.getBoundingClientRect().left,
          firstWordLines: range.getClientRects().length,
        };
      });
      expect(originalComparison.offset).toBeLessThan(2);
      expect(originalComparison.restoreRight).toBeLessThan(originalComparison.originalLeft);
      expect(originalComparison.firstWordLines).toBe(1);
    }
  }

  // When: the browser text size increases, the minimum card width increases with it.
  await page.addStyleTag({ content: ':root { font-size: 20px; }' });
  for (const width of [1300, 390]) {
    await page.setViewportSize({ width, height: 921 });
    // Then: wide screens scale the card minimum; narrow phones show one full-width card.
    const scaledGeometry = await page.locator('.column-mode-grid').evaluate((grid) => ({
      gridWidth: grid.getBoundingClientRect().width,
      cardWidth: grid.querySelector('.row-cell').getBoundingClientRect().width,
      rightEdge: Math.max(...[...grid.querySelectorAll('.row-cell')].map((card) => card.getBoundingClientRect().right)),
      gridRight: grid.getBoundingClientRect().right,
    }));
    expect(scaledGeometry.cardWidth).toBeGreaterThanOrEqual(Math.min(325, scaledGeometry.gridWidth) - 0.5);
    expect(scaledGeometry.rightEdge).toBeLessThanOrEqual(scaledGeometry.gridRight + 1);
  }
});

test('Stage 4 shows server recovery detail with a Stage 3 link', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const recoveryDetail = 'The saved review state cannot be read. Return to Stage 3 and run harmonization again.';

  // Given: the Stage 4 response reports unreadable review state.
  await page.route('**/stage-4/rows', async (route) => {
    await route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({ detail: recoveryDetail }),
    });
  });

  // When: the reviewer opens Stage 4.
  await page.goto(`/stage-4?file_id=${fileId}`);

  // Then: the server detail is visible and the recovery link keeps the file context.
  const error = page.locator('#reviewError');
  await expect(error).toBeVisible();
  await expect(error).toContainText(recoveryDetail);
  await expect(page.locator('#reviewTable')).toBeEmpty();
  await expect(page.locator('#stageFiveButton')).toBeDisabled();
  await expect(page.locator('#settingsButton')).toBeDisabled();
  const recoveryLink = error.getByRole('link', { name: 'Return to Stage 3' });
  await expect(recoveryLink).toHaveAttribute('href', `/stage-3?file_id=${fileId}`);
  await recoveryLink.click();
  await expect(page).toHaveURL(new RegExp(`/stage-3\\?file_id=${fileId}`));
});

test('Stage 4 shows save detail and the correct reload action', async ({ page }) => {
  await mockHarmonizeSuccess(page);
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Suggested' } });

  let failure = {
    status: 409,
    detail: 'Review state changed. Reload this page before saving again.',
  };
  await page.route('**/stage-4/overrides', async (route) => {
    await route.fulfill({
      status: failure.status,
      contentType: 'application/json',
      body: JSON.stringify({ detail: failure.detail }),
    });
  });

  // Given: another tab changes the review state before this page saves.
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  let input = page.locator('.target-value-input').first();

  // When: autosave receives the conflict.
  await input.fill('First local edit');

  // Then: the server detail and reload action are visible, and review is blocked.
  const error = page.locator('#reviewError');
  await expect(error).toContainText(failure.detail);
  await expect(error.getByRole('link', { name: 'Reload Stage 4' })).toBeVisible();
  await expect(error.getByRole('link', { name: 'Return to Stage 3' })).toHaveCount(0);
  await expect(page.locator('#stageFiveButton')).toBeDisabled();

  // Given: a new page later receives a non-retryable validation error.
  failure = {
    status: 400,
    detail: 'A review choice does not match the current harmonization result. Reload Stage 4.',
  };
  await page.reload();
  await waitForReviewRows(page);
  input = page.locator('.target-value-input').first();

  // When: autosave receives the validation detail.
  await input.fill('Second local edit');

  // Then: the specific detail replaces the generic error and blocks stale review.
  await expect(error).toContainText(failure.detail);
  await expect(error.getByRole('link', { name: 'Reload Stage 4' })).toBeVisible();
  await expect(page.locator('#stageFiveButton')).toBeDisabled();

  // Given: a new page later finds that the saved review document is unreadable.
  failure = {
    status: 409,
    detail: 'The saved review state cannot be read. Return to Stage 3 and run harmonization again.',
  };
  await page.reload();
  await waitForReviewRows(page);
  input = page.locator('.target-value-input').first();

  // When: autosave receives the terminal recovery response.
  await input.fill('Third local edit');

  // Then: stale cards are removed and only the Stage 3 recovery action remains.
  await expect(error).toContainText(failure.detail);
  await expect(page.locator('#reviewTable')).toBeEmpty();
  await expect(page.locator('#stageFiveButton')).toBeDisabled();
  await expect(error.getByRole('link', { name: 'Return to Stage 3' })).toBeVisible();
  await expect(error.getByRole('link', { name: 'Reload Stage 4' })).toHaveCount(0);
});

test('happy path flow: upload → analyze → harmonize → review → summary → download', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV file is uploaded and analyzed
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));

  // When: the user proceeds to harmonize
  await clickHarmonize(page);

  // Then: harmonize completes and review can continue
  await expect(page.locator('#reviewButton')).toBeEnabled();

  seedHarmonization(fileId, {
    0: { col_0001: 'Baz' },
    1: { col_0001: 'Baz' },
  });

  // Reopen the completed job from storage after replacing the initial mock with its saved summary.
  await page.evaluate(() => sessionStorage.removeItem('stage3HarmonizeJob'));
  const durableJobId = `e2e-job-${fileId}`;
  await page.goto(`/stage-3?file_id=${fileId}&job_id=${durableJobId}`);
  const stageThreeTable = page.locator('[data-column-outcome-table] .column-outcome-table');
  await expect(stageThreeTable).toBeVisible();
  await expect(stageThreeTable.getByRole('columnheader')).toHaveText([
    'Column',
    'Unique values harmonized',
    'Rows affected',
    'Status',
  ]);
  const stageThreeOutcome = stageThreeTable.locator('tbody tr').filter({ hasText: 'col_a' });
  await expect(stageThreeOutcome).toContainText('0 of 2');
  await expect(stageThreeOutcome).toContainText('2 of 3');
  await expect(page.locator('#stageThreeDial')).toHaveText('0');
  await expect(page.getByRole('heading', { name: 'Harmonization complete' })).toBeVisible();
  await expect(page.locator('#stageThreeHeadline')).toHaveText(
    '0 unique values were checked against an approved list',
  );
  await expect(page.getByRole('list', { name: 'Unique value results' })).toBeHidden();
  await expect(page.getByText('Confidence', { exact: true })).toHaveCount(0);

  await page.click('#reviewButton');
  await page.waitForURL(/\/stage-4/);
  await waitForReviewRows(page);

  await page.click('#stageFiveButton');
  await page.waitForURL(/\/stage-5/);
  await expect(page.locator('.quality-certificate')).toBeVisible();
  await expect(page.locator('[data-change-total="ai"]')).toHaveText('1 by AI');
  await expect(page.locator('[data-change-total="you"]')).toHaveText('0 by you');
  await expect(page.locator('[data-change-total="cells"]')).toHaveText('· 2 cells changed');
  await expect(page.locator('.provenance-line')).toHaveCount(0);

  const rows = await downloadCsvRows(page, fileId);
  expect(rows[0].col_a).toBe('Baz');

  // And: a real UI download reveals the Stage 5 start-over action.
  await expect(page.locator('#uploadNavAction')).toHaveClass(/hidden/);
  const downloadPromise = page.waitForEvent('download');
  await page.click('#downloadResults');
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.zip$/);
  await expect(page.locator('#uploadNavAction')).not.toHaveClass(/hidden/);
});

test('completed Stage 3 shows the durable dial, action table, and remaining columns', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const jobId = 'durable-stage-three-design';
  const summary = {
    total_terms: 7,
    changed_terms: 3,
    non_conformant_terms: 2,
    source_file_name: 'partner_submission.csv',
    reference_model_label: 'GDC',
    reference_model_version: '3.0',
    match_fidelity_counts: [],
    column_breakdowns: [
      {
        column_name: 'rewritten',
        label: 'rewritten',
        column_key: 'col_0000',
        output_column_index: 0,
        review_status: 'clear',
        total_rows: 20,
        changed_rows: 10,
        unchanged_rows: 10,
        unique_terms: 2,
        unique_terms_changed: 1,
        successfully_harmonized_terms: 1,
        unique_terms_unchanged: 1,
        non_conformant_terms: 0,
        match_fidelity_counts_changed: [],
      },
      {
        column_name: 'unchanged_unresolved',
        label: 'unchanged_unresolved',
        column_key: 'col_0001',
        output_column_index: 1,
        review_status: 'needs_attention',
        total_rows: 20,
        changed_rows: 0,
        unchanged_rows: 20,
        unique_terms: 2,
        unique_terms_changed: 0,
        successfully_harmonized_terms: 0,
        unique_terms_unchanged: 2,
        non_conformant_terms: 1,
        match_fidelity_counts_changed: [],
      },
      {
        column_name: 'failed_rewrite',
        label: 'failed_rewrite',
        column_key: 'col_0002',
        output_column_index: 2,
        review_status: 'needs_attention',
        total_rows: 20,
        changed_rows: 4,
        unchanged_rows: 16,
        unique_terms: 1,
        unique_terms_changed: 1,
        successfully_harmonized_terms: 0,
        unique_terms_unchanged: 0,
        non_conformant_terms: 1,
        match_fidelity_counts_changed: [],
      },
      {
        column_name: 'already_matched',
        label: 'already_matched',
        column_key: 'col_0003',
        output_column_index: 3,
        review_status: 'clear',
        total_rows: 20,
        changed_rows: 0,
        unchanged_rows: 20,
        unique_terms: 1,
        unique_terms_changed: 0,
        successfully_harmonized_terms: 0,
        unique_terms_unchanged: 1,
        non_conformant_terms: 0,
        match_fidelity_counts_changed: [],
      },
      {
        column_name: 'not_checked',
        label: 'not_checked',
        column_key: 'col_0004',
        output_column_index: 4,
        review_status: 'not_checked',
        total_rows: 20,
        changed_rows: 0,
        unchanged_rows: 20,
        unique_terms: 2,
        unique_terms_changed: 0,
        successfully_harmonized_terms: 0,
        unique_terms_unchanged: 2,
        non_conformant_terms: 0,
        match_fidelity_counts_changed: [],
      },
    ],
  };
  await page.route('**/stage-3/jobs/*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: jobId,
        status: 'succeeded',
        detail: 'Harmonization completed.',
        next_stage_url: `/stage-4?file_id=${fileId}&job_id=${jobId}&status=succeeded`,
        job_id_available: true,
        manifest_summary: summary,
      }),
    });
  });

  // Given: only a durable completed-job URL is available in a fresh browser session.
  await page.goto('/stage-1');
  await page.evaluate(() => sessionStorage.clear());

  // When: Stage 3 reloads the completed result from the job API.
  await page.goto(`/stage-3?file_id=${fileId}&job_id=${jobId}`);

  // Then: the result uses the durable display context and exact value partition.
  await expect(page.getByRole('heading', { name: 'Harmonization complete' })).toBeVisible();
  await expect(page.locator('#stageThreeContext')).toHaveText('partner_submission.csv · 20 rows');
  await expect(page.locator('#stageThreeDial')).toHaveText('66%');
  await expect(page.locator('#stageThreeHeadline')).toHaveText('66% of 6 unique values now match GDC 3.0');
  await expect(page.locator('#stageThreeHeadline strong')).toHaveText('GDC 3.0');
  await expect(page.getByRole('list', { name: 'Unique value results' }).getByRole('listitem')).toHaveText([
    '1 harmonized',
    '3 already matched',
    '2 not harmonized',
  ]);

  const table = page.locator('[data-column-outcome-table] .column-outcome-table');
  await expect(table).toBeVisible();
  await expect(table.locator('tbody tr')).toHaveCount(3);
  await expect(table.locator('tbody tr').nth(0)).toContainText('unchanged_unresolved');
  await expect(table.locator('tbody tr')).toContainText([
    'unchanged_unresolved',
    'failed_rewrite',
    'rewritten',
  ]);
  await expect(table.locator('tbody tr td:nth-child(2)')).toHaveText([
    '0 of 2',
    '0 of 1',
    '1 of 2',
  ]);
  await expect(table.locator('tbody tr td:nth-child(4)')).toHaveText([
    '1 unique value not harmonized',
    '1 unique value not harmonized',
    'All unique values now match',
  ]);
  await expect(table).not.toContainText('already_matched');
  await expect(table).not.toContainText('not_checked');

  const remaining = page.locator('[data-remaining-columns]');
  await expect(remaining).toContainText('2 columns passed through unchanged');
  await remaining.locator('summary').click();
  await expect(remaining.getByRole('heading', {
    name: '1 unique value already matched the approved list',
  })).toBeVisible();
  await expect(remaining.getByRole('heading', {
    name: '1 column has no approved list to check against',
  })).toBeVisible();
  await expect(remaining).toContainText('already_matched');
  await expect(remaining).toContainText('not_checked');
  await expect(remaining).not.toContainText('unchanged_unresolved');
  await expect(page.locator('#reviewButton')).toBeEnabled();

  // When: the user continues to verification.
  await page.locator('#reviewButton').click();

  // Then: the existing Stage 4 navigation contract remains unchanged.
  await page.waitForURL(/\/stage-4/);
});

const STAGE_THREE_SUMMARY_CASES = [
  {
    name: 'mixed counts',
    counts: { harmonized: 37, matched: 9, unresolved: 6 },
    dial: '88%',
    headline: '88% of 52 unique values now match CCDI v2.1',
    groups: [
      ['37 harmonized', 'normal'],
      ['9 already matched', 'normal'],
      ['6 not harmonized', 'attention'],
    ],
    tableStatus: '6 unique values not harmonized',
  },
  {
    name: 'nothing harmonized',
    counts: { harmonized: 0, matched: 0, unresolved: 52 },
    dial: '0%',
    headline: '0% of 52 unique values now match CCDI v2.1',
    groups: [
      ['0 harmonized', 'zero'],
      ['0 already matched', 'zero'],
      ['52 not harmonized', 'attention'],
    ],
    tableStatus: '52 unique values not harmonized',
  },
];

for (const scenario of STAGE_THREE_SUMMARY_CASES) {
  test(`Stage 3 summary shows ${scenario.name}`, async ({ page }) => {
    const jobId = `stage-three-summary-${scenario.name.replaceAll(' ', '-')}`;
    // Given: a completed job whose checked unique values split into the scenario's three groups
    await mockCompletedStageThreeJob(page, jobId, [stageThreeColumn(scenario.counts)]);
    await page.goto('/stage-1');
    await expect(page.locator('#stageThreeComplete')).toHaveCount(0);

    // When: Stage 3 loads the completed result
    await page.goto(`/stage-3?file_id=${STAGE_THREE_FILE_ID}&job_id=${jobId}`);

    // Then: the dial shows only the rounded-down share, the headline names the standard, and all groups render
    await expect(page.getByRole('heading', { name: 'Harmonization complete' })).toBeVisible();
    await expect(page.locator('#stageThreeContext')).toHaveText('clinical_samples.csv · 1,204 rows');
    await expect(page.locator('#stageThreeDial')).toHaveText(scenario.dial);
    await expect(page.locator('#stageThreeDial')).toHaveAttribute('aria-hidden', 'true');
    await expect(page.locator('#stageThreeHeadline')).toHaveText(scenario.headline);
    const groups = page.getByRole('list', { name: 'Unique value results' }).getByRole('listitem');
    await expect(groups).toHaveText(scenario.groups.map(([text]) => text));
    for (const [index, [, groupState]] of scenario.groups.entries()) {
      await expect(groups.nth(index)).toHaveAttribute('data-state', groupState);
    }
    await expect(page.locator('#stageThreeResultMessage')).toBeHidden();
    await expect(page.locator('[data-column-outcome-table] tbody tr td:nth-child(4)')).toHaveText([
      scenario.tableStatus,
    ]);
  });
}

test('Stage 3 summary says "the approved list" when the job recorded no standard name', async ({ page }) => {
  const jobId = 'stage-three-summary-no-standard-name';
  // Given: a completed mixed job that recorded no reference model label or version
  await mockCompletedStageThreeJob(
    page,
    jobId,
    [stageThreeColumn({ harmonized: 37, matched: 9, unresolved: 6 })],
    { label: null, version: null },
  );
  await page.goto('/stage-1');
  await expect(page.locator('#stageThreeComplete')).toHaveCount(0);

  // When: Stage 3 loads the completed result
  await page.goto(`/stage-3?file_id=${STAGE_THREE_FILE_ID}&job_id=${jobId}`);

  // Then: the headline ends with the generic list name and nothing is shown as a standard name
  await expect(page.locator('#stageThreeHeadline')).toHaveText('88% of 52 unique values now match the approved list');
  await expect(page.locator('#stageThreeHeadline strong')).toHaveCount(0);
  await expect(page.locator('#stageThreeContext')).toHaveText('clinical_samples.csv · 1,204 rows');
});

test('Stage 3 summary hides the empty table note when every value already matched', async ({ page }) => {
  const jobId = 'stage-three-summary-all-matched';
  // Given: a completed job whose checked values all matched the approved list before harmonization
  await mockCompletedStageThreeJob(page, jobId, [
    stageThreeColumn({ harmonized: 0, matched: 52, unresolved: 0 }),
  ]);
  await page.goto('/stage-1');
  await expect(page.locator('#stageThreeComplete')).toHaveCount(0);

  // When: Stage 3 loads the completed result
  await page.goto(`/stage-3?file_id=${STAGE_THREE_FILE_ID}&job_id=${jobId}`);

  // Then: the dial shows 100%, the empty-table note is hidden, and the column is listed as unchanged
  await expect(page.locator('#stageThreeDial')).toHaveText('100%');
  await expect(page.locator('#stageThreeHeadline')).toHaveText('100% of 52 unique values now match CCDI v2.1');
  await expect(page.getByRole('list', { name: 'Unique value results' }).getByRole('listitem')).toHaveText([
    '0 harmonized',
    '52 already matched',
    '0 not harmonized',
  ]);
  await expect(page.getByText('No reviewed columns are available for this dataset.')).toBeHidden();
  await expect(page.locator('[data-remaining-columns]')).toContainText('1 column passed through unchanged');
});

test('Stage 3 summary shows a gray dial when no values were checked', async ({ page }) => {
  const jobId = 'stage-three-summary-none-checked';
  // Given: a completed job whose only column has no approved list
  await mockCompletedStageThreeJob(page, jobId, [
    stageThreeColumn({ harmonized: 0, matched: 4, unresolved: 0, reviewStatus: 'not_checked' }),
  ]);
  await page.goto('/stage-1');
  await expect(page.locator('#stageThreeComplete')).toHaveCount(0);

  // When: Stage 3 loads the completed result
  await page.goto(`/stage-3?file_id=${STAGE_THREE_FILE_ID}&job_id=${jobId}`);

  // Then: the gray dial shows 0, the text beside it finishes that sentence once, and the groups are hidden
  await expect(page.locator('#stageThreeDial')).toHaveText('0');
  await expect(page.locator('#stageThreeDial')).toHaveClass(/stage-three-dial--empty/);
  await expect(page.locator('#stageThreeHeadline')).toHaveText(
    '0 unique values were checked against an approved list',
  );
  await expect(page.locator('#stageThreeHeadline')).toBeVisible();
  await expect(page.getByRole('list', { name: 'Unique value results' })).toBeHidden();
  await expect(page.locator('#stageThreeResultMessage')).toBeHidden();
  await expect(page.getByText('No reviewed columns are available for this dataset.')).toBeHidden();
  await expect(page.locator('[data-remaining-columns]')).toContainText('1 column passed through unchanged');
});

const INCONSISTENT_COUNT_STANDARDS = [
  {
    name: 'names the recorded standard in the meta line',
    standard: { label: 'CCDI', version: 'v2.1' },
    context: 'clinical_samples.csv · 1,204 rows · Checked against CCDI v2.1',
  },
  {
    name: 'omits the standard from the meta line when no name was recorded',
    standard: { label: null, version: 'v2.1' },
    context: 'clinical_samples.csv · 1,204 rows',
  },
];

for (const scenario of INCONSISTENT_COUNT_STANDARDS) {
  test(`Stage 3 summary without exact groups ${scenario.name}`, async ({ page }) => {
    const jobId = `stage-three-summary-inconsistent-${scenario.standard.label ?? 'unnamed'}`;
    // Given: a completed job that reports more harmonized and unresolved values than it checked
    const column = { ...stageThreeColumn({ harmonized: 4, matched: 0, unresolved: 3 }), unique_terms: 5 };
    expect(column.successfully_harmonized_terms + column.non_conformant_terms).toBeGreaterThan(column.unique_terms);
    await mockCompletedStageThreeJob(page, jobId, [column], scenario.standard);

    // When: Stage 3 loads the completed result
    await page.goto(`/stage-3?file_id=${STAGE_THREE_FILE_ID}&job_id=${jobId}`);

    // Then: the page treats the result like an earlier job instead of drawing a false partition
    await expect(page.locator('#stageThreeDial')).toBeHidden();
    await expect(page.locator('#stageThreeHeadline')).toBeHidden();
    await expect(page.getByRole('list', { name: 'Unique value results' })).toBeHidden();
    await expect(page.locator('#stageThreeResultMessage')).toHaveText(
      'Detailed value groups are not available for this result. Continue to Verify to review the changes.',
    );
    // And: with the headline hidden, only the meta line can name the standard
    await expect(page.locator('#stageThreeContext')).toHaveText(scenario.context);
    // And: the label, message, and meta line read top to bottom
    const label = await page.getByRole('heading', { level: 1, name: 'Harmonization complete' }).boundingBox();
    const message = await page.locator('#stageThreeResultMessage').boundingBox();
    const context = await page.locator('#stageThreeContext').boundingBox();
    expect(label.y + label.height).toBeLessThanOrEqual(message.y);
    expect(message.y + message.height).toBeLessThanOrEqual(context.y);
  });
}

test('an earlier completed Stage 3 job does not invent detailed value groups', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const jobId = 'legacy-stage-three-job';
  await page.route('**/stage-3/jobs/*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: jobId,
        status: 'succeeded',
        detail: 'Harmonization completed.',
        next_stage_url: `/stage-4?file_id=${fileId}&job_id=${jobId}&status=succeeded`,
        job_id_available: true,
        manifest_summary: {
          total_terms: 2,
          changed_terms: 1,
          non_conformant_terms: 0,
          reference_model_label: 'GDC',
          reference_model_version: '3.0',
          match_fidelity_counts: [],
          column_breakdowns: [{
            column_name: 'legacy_column',
            label: 'legacy_column',
            column_key: 'col_0000',
            output_column_index: 0,
            review_status: 'clear',
            total_rows: 2,
            changed_rows: 1,
            unchanged_rows: 1,
            unique_terms: 2,
            unique_terms_changed: 1,
            unique_terms_unchanged: 1,
            non_conformant_terms: 0,
            match_fidelity_counts_changed: [],
          }],
        },
      }),
    });
  });

  // Given: a completed job was stored before exact Stage 3 value groups existed.
  await page.goto('/stage-1');
  await page.evaluate(() => sessionStorage.clear());

  // When: Stage 3 reloads that earlier result from its durable job URL.
  await page.goto(`/stage-3?file_id=${fileId}&job_id=${jobId}`);

  // Then: the page preserves useful results without inventing a dial partition.
  await expect(page.getByRole('heading', { name: 'Harmonization complete' })).toBeVisible();
  await expect(page.locator('#stageThreeDial')).toBeHidden();
  await expect(page.locator('#stageThreeHeadline')).toBeHidden();
  await expect(page.locator('#stageThreeContext')).toHaveText('2 rows · Checked against GDC 3.0');
  await expect(page.getByRole('list', { name: 'Unique value results' })).toBeHidden();
  await expect(page.getByText(
    'Detailed value groups are not available for this result. Continue to Verify to review the changes.',
  )).toBeVisible();
  await expect(page.locator('[data-column-outcome-table]')).toContainText('Not recorded');
  await expect(page.locator('#reviewButton')).toBeEnabled();
});

test('Stage 5 confirms start-over after successful download and clears browser workflow state', async ({ page }) => {
  /*
   * Given: the user has reached Stage 5 with workflow state in session storage
   * When:  download fails, then succeeds, then the user cancels and confirms start-over
   * Then:  the start-over action appears only after success, cancel preserves state,
   *        and confirm clears Data Chord workflow keys before returning to Stage 1.
   */
  await mockHarmonizeSuccess(page);
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {});

  await page.click('#reviewButton');
  await page.waitForURL(/\/stage-4/);
  await waitForReviewRows(page);
  await page.click('#stageFiveButton');
  await page.waitForURL(/\/stage-5/);
  await page.getByRole('button', { name: /Change details/ }).waitFor({ state: 'visible' });

  // Given: workflow state exists, while an unrelated session key should be preserved.
  await page.evaluate(() => {
    sessionStorage.setItem('unrelatedKey', 'keep-me');
  });
  const keysBeforeStartOver = await page.evaluate(() => ({
    currentFileSession: sessionStorage.getItem('currentFileSession'),
    stage2Payload: sessionStorage.getItem('stage2Payload'),
    stage3HarmonizeJob: sessionStorage.getItem('stage3HarmonizeJob'),
    maxReachedStage: sessionStorage.getItem('maxReachedStage'),
    unrelatedKey: sessionStorage.getItem('unrelatedKey'),
  }));
  expect(keysBeforeStartOver.currentFileSession).not.toBeNull();
  expect(keysBeforeStartOver.stage2Payload).not.toBeNull();
  expect(keysBeforeStartOver.stage3HarmonizeJob).not.toBeNull();
  expect(keysBeforeStartOver.maxReachedStage).not.toBeNull();
  expect(keysBeforeStartOver.unrelatedKey).toBe('keep-me');
  await expect(page.locator('#uploadNavAction')).toHaveClass(/hidden/);

  // Given the browser fails to create its first local download.
  await page.evaluate(() => {
    const create = URL.createObjectURL.bind(URL);
    URL.createObjectURL = blob => {
      URL.createObjectURL = create;
      throw new Error('Download failed');
    };
  });

  // When: the download fails.
  await page.click('#downloadResults');

  // Then: the start-over action is still hidden.
  await expect(page.locator('#downloadError')).toBeVisible();
  await expect(page.locator('#uploadNavAction')).toHaveClass(/hidden/);

  // When: the download succeeds.
  await page.click('#downloadResults');

  // Then: the start-over action appears.
  await expect(page.locator('#uploadNavAction')).not.toHaveClass(/hidden/);

  // When: the user opens the dialog and cancels.
  await page.click('#startOverButton');
  await expect(page.locator('#startOverDialog')).toBeVisible();
  await page.click('#startOverCancel');

  // Then: they stay on Stage 5 and workflow state remains.
  await expect(page.locator('#startOverDialog')).toBeHidden();
  expect(page.url()).toContain('/stage-5');
  const keysAfterCancel = await page.evaluate(() => ({
    currentFileSession: sessionStorage.getItem('currentFileSession'),
    stage2Payload: sessionStorage.getItem('stage2Payload'),
    stage3HarmonizeJob: sessionStorage.getItem('stage3HarmonizeJob'),
    maxReachedStage: sessionStorage.getItem('maxReachedStage'),
    unrelatedKey: sessionStorage.getItem('unrelatedKey'),
  }));
  expect(keysAfterCancel).toEqual(keysBeforeStartOver);

  // When: the user confirms start-over.
  await page.click('#startOverButton');
  await page.click('#startOverConfirm');
  await page.waitForURL(/\/stage-1$/);

  // Then: Stage 1 is empty and only the Data Chord workflow keys were cleared.
  await expect(page.locator('#dropzoneCopy')).not.toHaveClass(/hidden/);
  await expect(page.locator('#analyzeButton')).toBeDisabled();
  const keysAfterConfirm = await page.evaluate(() => ({
    currentFileSession: sessionStorage.getItem('currentFileSession'),
    stage2Payload: sessionStorage.getItem('stage2Payload'),
    stage3HarmonizeJob: sessionStorage.getItem('stage3HarmonizeJob'),
    maxReachedStage: sessionStorage.getItem('maxReachedStage'),
    unrelatedKey: sessionStorage.getItem('unrelatedKey'),
  }));
  expect(keysAfterConfirm).toEqual({
    currentFileSession: null,
    stage2Payload: null,
    stage3HarmonizeJob: null,
    maxReachedStage: null,
    unrelatedKey: 'keep-me',
  });
});

test('Stage 5 shows recovery detail when the reviewed download cannot be prepared', async ({ page }) => {
  const fileId = '0123456789abcdef0123456789abcdef';
  const recoveryDetail = 'The saved review state cannot be read. Return to Stage 3 and run harmonization again.';

  // Given: the review cannot be prepared because its saved state is unreadable.
  await page.route('**/stage-5/review', async (route) => {
    await route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({ detail: recoveryDetail }),
    });
  });

  // When: the reviewer opens Stage 5.
  await page.goto(`/stage-5?file_id=${fileId}`);

  // Then: summary recovery detail and a Stage 3 link are shown in the header card without opening anything.
  const summaryError = page.locator('.quality-certificate #changeFlow .change-flow__message');
  await expect(summaryError).toBeVisible();
  await expect(page.getByRole('button', { name: /Change details/ })).toHaveCount(0);
  await expect(summaryError).toContainText(recoveryDetail);
  const summaryRecoveryLink = summaryError.getByRole('link', { name: 'Return to Stage 3' });
  await expect(summaryRecoveryLink).toHaveAttribute('href', `/stage-3?file_id=${fileId}`);


});

test('Stage 2 list opens a takeover on row click', async ({ page }) => {
  /*
   * Given: a CSV is analyzed and Stage 2 lands on the list view
   * When:  a row is clicked
   * Then:  the takeover opens with "Your column" + "Target common data element"
   *        panes; closing the takeover returns to the list.
   */
  await mockColumnDetail(page);
  await uploadAndAnalyze(page, fileFixture('basic.csv'));

  // Negative: takeover starts hidden
  await expect(page.locator('#takeover')).toHaveClass(/hidden/);
  // List rows render
  const row = page.locator('#mappingRows .mapping-row').first();
  await expect(row).toBeVisible();

  // Open takeover
  await row.click();
  await expect(page.locator('#takeover')).not.toHaveClass(/hidden/);
  await expect(page.locator('.takeover-pane--data .takeover-pane-title')).toHaveText(/your column/i);
  await expect(page.locator('.takeover-pane--target .takeover-pane-title')).toHaveText(/target common data element/i);

  // Close via the ✕ button
  await page.locator('.takeover-btn--close').click();
  await expect(page.locator('#takeover')).toHaveClass(/hidden/);
});

test('Stage 2 displays special and non-string source values as plain text', async ({ page }) => {
  // Given: the mapping list has source values that include HTML and quotes.
  await _openStage2SearchHarness(page);
  const values = ['<b title="quoted">A & B</b> \'single\'', null, 42, false];
  await page.route('**/stage-2/column-detail/**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        column_key: 'col_0000',
        profile: {
          total_rows: 4,
          distinct_values: values.map((value) => ({ value, count: 1 })),
          null_count: 1,
          total_distinct: 4,
        },
        selected_pvs: [],
      }),
    });
  });
  await expect(page.locator('#takeover')).toHaveClass(/hidden/);

  // When: the user opens the source column.
  await page.locator('.mapping-row[data-key="col_0000"]').click();

  // Then: labels and tooltip attributes preserve the values without markup.
  const samples = page.locator('#dataList .v');
  await expect(samples).toHaveText([values[0], '', '42', 'false']);
  for (let index = 0; index < values.length; index += 1) {
    await expect(samples.nth(index)).toHaveAttribute('title', String(values[index] ?? ''));
  }
  await expect(samples.locator('*')).toHaveCount(0);
});

test('Stage 2 fuzzy column search preserves the selected sort', async ({ page }) => {
  // Given: the column list uses reverse file order and exposes an accessible result count.
  await _openStage2SearchHarness(page);
  await page.locator('#columnSortBtn').click();
  const searchInput = page.locator('#colSearch');
  await expect(searchInput).toHaveAttribute('aria-label', 'Filter source columns');
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(3);

  // When: the user searches with an adjacent letter swap.
  await searchInput.fill('diagonsis');

  // Then: both diagnosis columns remain in reverse file order and the count is announced.
  await expect(page.locator('.mapping-row-col-text')).toHaveText([
    'diagnosis_secondary',
    'diagnosis_primary',
  ]);
  await expect(page.locator('#columnSearchStatus')).toHaveText('2 results');
});

test('Stage 2 target search ranks typo matches inside existing sections', async ({ page }) => {
  // Given: a column has one AI target and two alternative targets.
  await _openStage2SearchHarness(page);
  await page.locator('.mapping-row', { hasText: 'diagnosis_primary' }).click();
  await page.locator('#cdePicker').click();
  const searchInput = page.locator('#ddSearch');
  await expect(searchInput).toHaveAttribute('aria-label', 'Search target common data elements');
  await expect(page.locator('.dd-section-label').first()).toHaveText('AI suggestions');

  // When: the user misspells both words in the target name.
  await searchInput.fill('primry diagonsis');

  // Then: the intended AI target remains, other targets disappear, and its section stays first.
  await expect(page.locator('.dd-opt')).toHaveCount(1);
  await expect(page.locator('.dd-opt')).toHaveAttribute('data-value', 'primary_diagnosis');
  await expect(page.locator('.dd-section-label').first()).toHaveText('AI suggestions');
  await expect(page.locator('.dd-search-status')).toHaveText('1 result');
});

test('Stage 2 rename search finds and selects a misspelled standard', async ({ page }) => {
  // Given: the rename control is open for a mapped column.
  await _openStage2SearchHarness(page);
  await page.locator('.mapping-row', { hasText: 'diagnosis_primary' }).click();
  await page.locator('.takeover-rename-off').click();
  await page.locator('.takeover-rename-pick').click();
  const searchInput = page.locator('.rename-dd-search input');
  await expect(searchInput).toHaveAttribute('aria-label', 'Search rename standards');

  // When: the user searches with two spelling mistakes and selects the result.
  await searchInput.fill('primry diagonsis');
  await expect(page.locator('.rename-dd-opt')).toHaveCount(1);
  await page.locator('.rename-dd-opt').click();

  // Then: the intended standard becomes the selected rename target.
  await expect(page.locator('.takeover-rename-target')).toHaveText('Primary Diagnosis');
});

test('Stage 2 splits picker sections by mapping kind', async ({ page }) => {
  // Given columns with standard term lists, pass-through targets, and unmapped values.
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'mixed.csv',
    external_version_number: '11.0.4',
    total_rows: 5,
    columns: [
      _stage2Column('col_0000', 'diagnosis'),
      _stage2Column('col_0001', 'notes'),
      _stage2Column('col_0002', 'age_value'),
      _stage2Column('col_0003', 'unknown_field'),
      _stage2Column('col_0004', 'empty_col'),
      _stage2Column('col_0005', 'low_match'),
    ],
    cde_targets: {
      col_0000: [{ target: 'dx', similarity: 0.95 }],
      col_0001: [{ target: 'notes_cde', similarity: 0.9 }],
      col_0002: [{ target: 'age_cde', similarity: 0.9 }],
      col_0004: [{ target: 'empty_dx', similarity: 0.8 }],
      col_0005: [{ target: 'low_dx', similarity: 0.8 }],
    },
    column_summaries: {
      col_0000: { value_overlap_ratio: 0.8 },
      col_0001: { value_overlap_ratio: null },
      col_0002: { value_overlap_ratio: null },
      col_0003: { value_overlap_ratio: null },
      col_0004: { value_overlap_ratio: null },
      col_0005: { value_overlap_ratio: 0.0 },
    },
    manual_overrides: {},
    manifest: { column_mappings: {} },
  };
  const cdeCatalog = [
    _stage2Cde('dx', 'pv'),
    _stage2Cde('empty_dx', 'pv'),
    _stage2Cde('low_dx', 'pv'),
    _stage2Cde('notes_cde', 'passthrough'),
    _stage2Cde('age_cde', 'passthrough'),
  ];

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  await page.route('**/stage-2/column-detail/**', async (route) => {
    const url = new URL(route.request().url());
    const columnKey = decodeURIComponent(url.pathname.split('/').at(-1) ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        column_key: columnKey,
        profile: {
          column_key: columnKey,
          total_rows: 5,
          distinct_values: [
            { value: 'Lung', count: 1 },
            { value: 'Breast', count: 1 },
            { value: 'Glioma', count: 1 },
            { value: 'Other', count: 1 },
            { value: 'Unknown', count: 1 },
          ],
          null_count: 0,
          total_distinct: 5,
          null_pct: 0.0,
          is_all_unique: true,
        },
        match_counts: { dx: 4, empty_dx: 0, low_dx: 0 },
        overlap_by_cde: { dx: 0.8, empty_dx: 0.0, low_dx: 0.0 },
        cde_types: { dx: 'pv', empty_dx: 'pv', low_dx: 'pv', notes_cde: 'passthrough', age_cde: 'passthrough' },
        selected_pvs: ['Breast', 'Glioma', 'Lung', 'Other'],
      }),
    });
  });

  await page.goto('/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4');

  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(6);
  await expect(page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-fit')).toHaveText('80%');
  await expect(page.locator('.mapping-row', { hasText: 'low_match' }).locator('.mapping-row-fit')).toHaveText('0%');
  await expect(page.locator('.mapping-row', { hasText: 'notes' }).locator('.mapping-row-fit--na')).toHaveText('N/A');
  await expect(page.locator('.mapping-row', { hasText: 'age_value' }).locator('.mapping-row-fit--na')).toHaveText('N/A');

  // When the reviewer opens the diagnosis column picker.
  await page.locator('.mapping-row', { hasText: 'diagnosis' }).click();
  await page.locator('#cdePicker').click();

  // Then the picker separates targets with and without permissible values.
  await expect(page.locator('.dd-section-label', { hasText: 'Common data elements with permissible values' })).toBeVisible();
  await expect(page.locator('.dd-section-label', { hasText: 'Common data elements with no permissible values' })).toBeVisible();
  const passthroughRow = page.locator('.dd-section--rename-only .dd-opt', { hasText: 'notes_cde' });
  await expect(passthroughRow).toBeVisible();
  await expect(passthroughRow).not.toContainText('5 matches');
  // Single right-edge "Pass-through" cell replaces the prior N/A text + pill pair.
  await expect(passthroughRow).toContainText('Pass-through');
  await expect(passthroughRow.locator('.type-badge--passthrough')).toHaveCount(0);
  await expect(passthroughRow.locator('.count')).toHaveAttribute(
    'data-fast-tooltip',
    'This target common data element has no permissible values to harmonize against. Your data will be left unchanged.',
  );

  await page.locator('.dd-section--rename-only .dd-opt', { hasText: 'notes_cde' }).click();

  // After overriding diagnosis to a pass-through CDE, the fit cell shows that
  // no permissible-value comparison applies.
  await expect(page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-fit--na')).toHaveText('N/A');
});

test('Stage 2 settings sidebar filters rows by mapping outcome', async ({ page }) => {
  // Given a mapping page with all three mapping outcomes.
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'mixed.csv',
    external_version_number: '11.0.4',
    total_rows: 5,
    columns: [
      _stage2Column('col_0000', 'dx_col'),
      _stage2Column('col_0001', 'age_col'),
      _stage2Column('col_0002', 'notes_col'),
      _stage2Column('col_0003', 'junk_col'),
    ],
    cde_targets: {
      col_0000: [{ target: 'dx_cde', similarity: 0.95 }],
      col_0001: [{ target: 'age_cde', similarity: 0.9 }],
      col_0002: [{ target: 'notes_cde', similarity: 0.9 }],
      // junk_col deliberately omitted — exercises the No-Mapping cell.
    },
    column_summaries: {
      col_0000: { value_overlap_ratio: 0.8 },
      col_0001: { value_overlap_ratio: null },
      col_0002: { value_overlap_ratio: null },
      col_0003: { value_overlap_ratio: null },
    },
    manual_overrides: {},
    manifest: { column_mappings: {} },
  };
  const cdeCatalog = [
    _stage2Cde('dx_cde', 'pv'),
    _stage2Cde('age_cde', 'passthrough'),
    _stage2Cde('notes_cde', 'passthrough'),
  ];

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  await page.route('**/stage-2/column-detail/**', async (route) => {
    const url = new URL(route.request().url());
    const columnKey = decodeURIComponent(url.pathname.split('/').at(-1) ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        column_key: columnKey,
        profile: {
          column_key: columnKey,
          total_rows: 5,
          distinct_values: [{ value: 'a', count: 1 }],
          null_count: 0,
          total_distinct: 1,
          null_pct: 0.0,
          is_all_unique: true,
        },
        match_counts: { dx_cde: 0, age_cde: 0 },
        overlap_by_cde: { dx_cde: 0.0, age_cde: 0.0 },
        cde_types: { dx_cde: 'pv', age_cde: 'passthrough', notes_cde: 'passthrough' },
        selected_pvs: [],
      }),
    });
  });

  await page.goto('/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4');

  // Negative: takeover starts hidden, all four rows render, ordering matches CSV.
  await expect(page.locator('#takeover')).toHaveClass(/hidden/);
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(4);

  // The sidebar starts closed, then shows rewrite/pass-through/unmapped counts.
  await expect(page.locator('#filterSidebar')).toHaveClass(/hidden/);
  await page.locator('#filterSidebarTrigger').click();
  await expect(page.locator('#filterSidebar')).not.toHaveClass(/hidden/);
  await expect(page.locator('.fm-check[data-outcome="rewrite"] .fm-check-count')).toHaveText('1 / 4');
  await expect(page.locator('.fm-check[data-outcome="passthrough"] .fm-check-count')).toHaveText('2 / 4');
  await expect(page.locator('.fm-check[data-outcome="unchanged"] .fm-check-count')).toHaveText('1 / 4');

  // When the reviewer hides the pass-through outcome.
  await page.locator('.fm-check[data-outcome="passthrough"]').click();
  // Then only the matching rows remain visible.
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(2);
  await expect(page.locator('#mappingRows')).toContainText('dx_col');
  await expect(page.locator('#mappingRows')).toContainText('junk_col');
  await expect(page.locator('#mappingRows')).not.toContainText('age_col');
  await expect(page.locator('#mappingRows')).not.toContainText('notes_col');

  // Resetting restores all four rows in CSV input order.
  await page.locator('.fs-reset').click();
  const rowHeaders = page.locator('#mappingRows .mapping-row .mapping-row-col');
  await expect(rowHeaders).toHaveCount(4);
  await expect(rowHeaders.nth(0)).toContainText('dx_col');
  await expect(rowHeaders.nth(1)).toContainText('age_col');
  await expect(rowHeaders.nth(2)).toContainText('notes_col');
  await expect(rowHeaders.nth(3)).toContainText('junk_col');

  // Override dx_col (the only PV-mapped column) to the pass-through CDE.
  // The outcome counts follow the override through _effectiveCde.
  await page.locator('.mapping-row', { hasText: 'dx_col' }).click();
  await page.locator('#cdePicker').click();
  await page.locator('.dd-section--rename-only .dd-opt', { hasText: 'notes_cde' }).click();
  await page.locator('.takeover-btn--close').click();
  await expect(page.locator('#takeover')).toHaveClass(/hidden/);

  await expect(page.locator('.fm-check[data-outcome="rewrite"] .fm-check-count')).toHaveText('0 / 4');
  await expect(page.locator('.fm-check[data-outcome="passthrough"] .fm-check-count')).toHaveText('3 / 4');
});

test('Stage 2 empty-column filter uses full-column value presence', async ({ page }) => {
  // Given one empty column and one with a value after the first displayed rows.
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'late-values.csv',
    external_version_number: '11.0.4',
    total_rows: 6,
    columns: [
      _stage2Column('col_0000', 'late_value', {
        has_non_empty_values: true,
      }),
      _stage2Column('col_0001', 'all_blank', {
        has_non_empty_values: false,
      }),
    ],
    cde_targets: {},
    column_summaries: {
      col_0000: { value_overlap_ratio: null },
      col_0001: { value_overlap_ratio: null },
    },
    manual_overrides: {},
    manifest: { column_mappings: {} },
  };

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml([]),
    });
  });

  // When the reviewer opens the mapping page.
  await page.goto('/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4');

  // Then only the column containing a value appears until empty columns are enabled.
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(1);
  await expect(page.locator('#mappingRows')).toContainText('late_value');
  await expect(page.locator('#mappingRows')).not.toContainText('all_blank');

  await page.locator('#filterSidebarTrigger').click();
  await expect(page.locator('.fm-check[data-toggle="showEmpty"] .fm-check-count')).toHaveText('1 / 2');
  await page.locator('.fm-check[data-toggle="showEmpty"]').click();
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(2);
});

test('Stage 2 submits selected column renames for harmonization', async ({ page }) => {
  // Given a column with a proposed output name and renaming initially disabled.
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'rename.csv',
    external_version_number: '11.0.4',
    total_rows: 1,
    columns: [_stage2Column('col_0000', 'diagnosis')],
    cde_targets: {
      col_0000: [{ target: 'primary_diagnosis', similarity: 0.95 }],
    },
    column_summaries: {
      col_0000: { value_overlap_ratio: 1.0 },
    },
    manual_overrides: {},
    manifest: {
      column_mappings: {
        col_0000: { column_name: 'diagnosis', cde_key: 'primary_diagnosis', cde_id: 101 },
      },
    },
  };
  const cdeCatalog = [{
    cde_id: 101,
    cde_key: 'primary_diagnosis',
    label: 'Primary Diagnosis',
    description: 'Diagnosis description',
    cde_type: 'pv',
  }];

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  const choicesRequests = [];
  await page.route('**/stage-2/choices', async (route) => {
    const body = route.request().postDataJSON?.() ?? {};
    choicesRequests.push(body);
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ file_id: body.file_id }),
    });
  });
  const harmonizeRequests = [];
  await page.route('**/stage-3/harmonize', async (route) => {
    harmonizeRequests.push(route.request().postDataJSON?.() ?? {});
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: 'rename-job',
        status: 'succeeded',
        detail: 'Harmonization completed.',
        next_stage_url: '/stage-4',
        job_id_available: true,
        manifest_summary: null,
      }),
    });
  });

  await page.goto('/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4');

  // Negative: no rename has been handed off yet.
  const before = await page.evaluate(() => JSON.parse(sessionStorage.getItem('stage2Payload')).column_renames);
  expect(before).toBeUndefined();

  // When the reviewer enables renaming and starts harmonization.
  await page.locator('#filterSidebarTrigger').click();
  await page.locator('.fs-rename-toggle').click();
  await page.locator('#harmonizeButton').click();
  await page.waitForURL(/\/stage-3/);

  // Then the saved choices and job request use the reviewed column name and upload.
  expect(choicesRequests).toEqual([{
    file_id: 'abcdef0123456789abcdef0123456789',
    manual_overrides: {},
    column_renames: { col_0000: 'Primary Diagnosis' },
  }]);
  expect(harmonizeRequests).toHaveLength(1);
  expect(harmonizeRequests[0]).toEqual({ file_id: 'abcdef0123456789abcdef0123456789' });
  const durableJobIdentity = await page.evaluate(() => JSON.parse(sessionStorage.getItem('stage3HarmonizeJob')));
  expect(durableJobIdentity).toMatchObject({
    job_id: 'rename-job',
    file_id: 'abcdef0123456789abcdef0123456789',
  });
  expect(new URL(page.url()).searchParams.get('job_id')).toBe('rename-job');
});

test('Stage 2 restores overridden column details one request at a time', async ({ page }) => {
  // Given two saved overrides that need column details.
  const fileId = 'abcdef0123456789abcdef0123456789';
  const payload = {
    file_id: fileId,
    file_name: 'overrides.csv',
    external_version_number: '11.0.4',
    total_rows: 2,
    columns: [_stage2Column('col_0000', 'first'), _stage2Column('col_0001', 'second')],
    cde_targets: {},
    column_summaries: {
      col_0000: { value_overlap_ratio: 0.0 },
      col_0001: { value_overlap_ratio: 0.0 },
    },
    manual_overrides: { col_0000: 'dx', col_0001: 'dx' },
    manifest: { column_mappings: {} },
  };
  const cdeCatalog = [_stage2Cde('dx', 'pv')];
  let activeRequests = 0;
  let maximumActiveRequests = 0;
  let completedRequests = 0;

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  await page.route('**/stage-2/column-detail/**', async (route) => {
    const url = new URL(route.request().url());
    const columnKey = decodeURIComponent(url.pathname.split('/').at(-1) ?? '');
    activeRequests += 1;
    maximumActiveRequests = Math.max(maximumActiveRequests, activeRequests);
    try {
      await new Promise((resolve) => setTimeout(resolve, 75));
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          column_key: columnKey,
          profile: {
            column_key: columnKey,
            total_rows: 1,
            distinct_values: [{ value: columnKey, count: 1 }],
            null_count: 0,
            total_distinct: 1,
            null_pct: 0.0,
            is_all_unique: true,
          },
          match_counts: { dx: 0 },
          overlap_by_cde: { dx: 0.0 },
          cde_types: { dx: 'pv' },
          selected_pvs: ['allowed'],
        }),
      });
      completedRequests += 1;
    } finally {
      activeRequests -= 1;
    }
  });

  // When the reviewer reopens the mapping page.
  await page.goto(`/stage-2?file_id=${fileId}&data_model_key=gc&external_version_number=11.0.4`);
  // Then both details load in sequence and both rows appear.
  await expect.poll(() => completedRequests).toBe(2);

  expect(maximumActiveRequests).toBe(1);
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(2);
});

test('Stage 2 picker surfaces all AI candidates as separate rows', async ({ page }) => {
  // Given two ranked suggestions for a diagnosis column.
  const payload = {
    file_id: 'abcdef0123456789abcdef0123456789',
    file_name: 'multi.csv',
    external_version_number: '11.0.4',
    total_rows: 5,
    columns: [_stage2Column('col_0000', 'diagnosis'), _stage2Column('col_0001', 'notes')],
    cde_targets: {
      col_0000: [
        { target: 'dx', similarity: 0.95 },
        { target: 'dx_alt', similarity: 0.82 },
      ],
      col_0001: [{ target: 'notes_cde', similarity: 0.9 }],
    },
    column_summaries: {
      col_0000: { value_overlap_ratio: 0.8 },
      col_0001: { value_overlap_ratio: null },
    },
    manual_overrides: {},
    manifest: { column_mappings: {} },
  };
  const cdeCatalog = [
    _stage2Cde('dx', 'pv'),
    _stage2Cde('dx_alt', 'pv'),
    _stage2Cde('other_dx', 'pv'),
    _stage2Cde('notes_cde', 'passthrough'),
  ];

  await page.route(`**/stage-1/analysis/${payload.file_id}`, (route) => route.fulfill({ json: payload }));
  await page.addInitScript((stagePayload) => {
    sessionStorage.setItem('stage2Payload', JSON.stringify(stagePayload));
    sessionStorage.setItem('maxReachedStage', 'mapping');
  }, payload);
  await page.route('**/stage-2?**', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/html',
      body: _stage2HarnessHtml(cdeCatalog),
    });
  });
  await page.route('**/stage-2/column-detail/**', async (route) => {
    const url = new URL(route.request().url());
    const columnKey = decodeURIComponent(url.pathname.split('/').at(-1) ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        column_key: columnKey,
        profile: {
          column_key: columnKey,
          total_rows: 5,
          distinct_values: [
            { value: 'Lung', count: 1 },
            { value: 'Breast', count: 1 },
          ],
          null_count: 0,
          total_distinct: 2,
          null_pct: 0.0,
          is_all_unique: false,
        },
        match_counts: { dx: 2, dx_alt: 1, other_dx: 0 },
        overlap_by_cde: { dx: 1.0, dx_alt: 0.5, other_dx: 0.0 },
        cde_types: { dx: 'pv', dx_alt: 'pv', other_dx: 'pv', notes_cde: 'passthrough' },
        selected_pvs: ['Lung', 'Breast'],
      }),
    });
  });

  // When the reviewer opens the mapped column and its picker.
  await page.goto('/stage-2?file_id=abcdef0123456789abcdef0123456789&data_model_key=gc&external_version_number=11.0.4');

  // Open takeover for the diagnosis column, then open the picker.
  await page.locator('.mapping-row', { hasText: 'diagnosis' }).click();
  await page.locator('#cdePicker').click();

  // Then both candidates appear under AI suggestions in their ranked order.
  await expect(
    page.locator('.dd-section-label', { hasText: 'AI suggestions' })
  ).toBeVisible();
  const suggestionRows = page.locator('#pickerDropdown .dd-opt.ai');
  await expect(suggestionRows).toHaveCount(2);
  await expect(suggestionRows.nth(0)).toContainText('dx');
  await expect(suggestionRows.nth(1)).toContainText('dx_alt');
  await expect(suggestionRows.nth(0).locator('.ai-badge')).toHaveCount(0);

  // Each overlap candidate appears exactly once across the whole dropdown.
  await expect(page.locator('#pickerDropdown .dd-opt[data-value="dx"]')).toHaveCount(1);
  await expect(page.locator('#pickerDropdown .dd-opt[data-value="dx_alt"]')).toHaveCount(1);

  // The default state reflects the top overlap candidate.
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-target')
  ).toContainText('dx');
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-status.mapping-ico--rewrite')
  ).toBeVisible();

  // Picking the second overlap candidate keeps the row as a rewrite outcome.
  await suggestionRows.nth(1).click();
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-target')
  ).toContainText('dx_alt');
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-status.mapping-ico--rewrite')
  ).toBeVisible();
  // The picker badge still marks that the selected CDE came from AI ranking.
  await expect(page.locator('#cdePicker .ai-badge')).toBeVisible();
  await expect(page.locator('#cdePicker .ai-badge')).toHaveText('AI suggestion');

  // Picking another catalog CDE updates the target and still remains a rewrite
  // outcome because the selected CDE is PV-backed.
  await page.locator('#cdePicker').click();
  await page.locator('#pickerDropdown .dd-opt[data-value="other_dx"]').click();
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-target')
  ).toContainText('other_dx');
  await expect(
    page.locator('.mapping-row', { hasText: 'diagnosis' }).locator('.mapping-row-status.mapping-ico--rewrite')
  ).toBeVisible();
});

test('TSV flow preserves TSV format through download', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a TSV file is uploaded and analyzed
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.tsv'), 0);

  // When: the user harmonizes and downloads the result
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0000: 'Baz, still one cell' } });

  // Then: the exported tabular payload is TSV and keeps comma-bearing values intact
  const rows = await downloadTsvRows(page, fileId);
  expect(rows[0].col_a).toBe('Baz, still one cell');
  expect(rows[0].col_b).toBe('value, one');
});

test('XLSX flow selects a worksheet and preserves XLSX format through download', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a workbook is uploaded and the second worksheet is selected
  const workbookPath = createWorkbookFixture();
  const fileId = await uploadAndAnalyzeSheet(page, workbookPath, 'Patients');

  // When: the user harmonizes and downloads the result
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0000: 'Baz, still one cell' } });

  // Then: the selected worksheet is exported as XLSX and comma-bearing values stay in one cell
  const patientRows = await downloadWorkbookRows(page, fileId, 'Patients');
  expect(patientRows[0]).toEqual(['col_a', 'col_b']);
  expect(patientRows[1]).toEqual(['Baz, still one cell', 'value, one']);
  const keptRows = await downloadWorkbookRows(page, fileId, 'Keep');
  expect(keptRows[1]).toEqual(['unchanged']);
});

test('override propagation applies to all instances in a column', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with repeated terms in a column
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Suggested' }, 1: { col_0001: 'Suggested' } });

  // When: the user overrides the term once
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  }).first();
  await card.locator('.target-value-input').fill('Baz');
  await page.waitForResponse((response) => response.url().includes('/stage-4/overrides') && response.ok());

  // Then: download applies override to all matching rows in that column
  const rows = await downloadCsvRows(page, fileId);
  expect(rows[0].col_a).toBe('Baz');
  expect(rows[1].col_a).toBe('Baz');
  expect(rows[2].col_a).toBe('Bar');
});

test('duplicate headers keep positional changes and overrides separate', async ({ page }, testInfo) => {
  await mockHarmonizeSuccess(page);
  const csvPath = testInfo.outputPath('duplicate-headers.csv');
  fs.mkdirSync(path.dirname(csvPath), { recursive: true });
  fs.writeFileSync(
    csvPath,
    'record_id,status,status\nRID-1,first raw,second raw\nRID-2,first other,second other\n',
  );

  // Given: two source columns have the same visible header but different positions.
  const fileId = await uploadAndAnalyze(page, csvPath);
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {
    0: { col_0001: 'first suggested', col_0002: 'second suggested' },
  });

  // When: the reviewer gives each positional column a different final value.
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const columnPills = page.locator('.batch-progress-item.column-pill');
  await expect(columnPills).toHaveCount(2);
  await expect(columnPills).toContainText(['status', 'status']);

  await columnPills.nth(0).click();
  await expect(page.locator('.target-value-input')).toHaveValue('first suggested');
  const firstSave = page.waitForResponse(
    (response) => response.url().includes('/stage-4/overrides') && response.ok(),
  );
  await page.locator('.target-value-input').fill('first reviewed');
  await firstSave;

  await columnPills.nth(1).click();
  await expect(page.locator('.target-value-input')).toHaveValue('second suggested');
  const secondSave = page.waitForResponse(
    (response) => response.url().includes('/stage-4/overrides') && response.ok(),
  );
  await page.locator('.target-value-input').fill('second reviewed');
  await secondSave;

  // Then: the exported duplicate columns retain their order and distinct values.
  const response = await page.request.post('/stage-5/download', { data: { file_id: fileId } });
  expect(response.ok()).toBeTruthy();
  const table = await parseDownloadedCsvTable(response);
  expect(table.headers).toEqual(['record_id', 'status', 'status']);
  expect(table.rows[0]).toEqual(['RID-1', 'first reviewed', 'second reviewed']);
  expect(table.rows[1]).toEqual(['RID-2', 'first other', 'second other']);
});

test('an override for a repeated value reaches every matching row', async ({ page }, testInfo) => {
  await mockHarmonizeSuccess(page);
  const rowCount = 60;
  const csvPath = testInfo.outputPath('repeated-value.csv');
  fs.mkdirSync(path.dirname(csvPath), { recursive: true });
  const rows = Array.from({ length: rowCount }, (_, index) => `RID-${index + 1},Foo`);
  fs.writeFileSync(csvPath, `record_id,col_a\n${rows.join('\n')}\n`);

  // Given: one source value occurs beyond the old small-row boundary.
  const fileId = await uploadAndAnalyze(page, csvPath);
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  const changes = Object.fromEntries(
    Array.from({ length: rowCount }, (_, index) => [index, { col_0001: 'Suggested' }]),
  );
  seedHarmonization(fileId, changes);

  // When: the reviewer changes the repeated value once.
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  });
  await expect(card.locator('.entry-row-label')).toHaveText('60 rows');
  const plainTextComparison = await card.evaluate((element) => {
    const current = element.querySelector('.target-value-input');
    const original = element.querySelector('.original-context-value');
    const currentStyle = getComputedStyle(current);
    const originalStyle = getComputedStyle(original);
    return {
      horizontalOffset: Math.abs(current.getBoundingClientRect().left - original.getBoundingClientRect().left),
      currentFont: [currentStyle.fontFamily, currentStyle.fontSize, currentStyle.lineHeight],
      originalFont: [originalStyle.fontFamily, originalStyle.fontSize, originalStyle.lineHeight],
      currentWeight: currentStyle.fontWeight,
      originalWeight: originalStyle.fontWeight,
    };
  });
  expect(plainTextComparison.horizontalOffset).toBeLessThan(2);
  expect(plainTextComparison.originalFont).toEqual(plainTextComparison.currentFont);
  expect(plainTextComparison.currentWeight).toBe('600');
  expect(plainTextComparison.originalWeight).toBe('500');
  // When: the row count is selected, only source context opens.
  await card.locator('.entry-row-label').click();
  // Then: the popup shows the matching source rows, not the value editor.
  await expect(page.locator('.row-context-dialog')).toBeVisible();
  await expect(page.locator('.row-context-table')).toContainText('RID-1');
  await expect(page.locator('.row-context-table')).toContainText('Foo');
  await expect(page.locator('.pv-selection-dialog')).toHaveCount(0);
  await page.locator('.row-context-close-btn').click();

  // When: the free-text card background is selected.
  await card.locator('.original-context-value').click();
  // Then: its existing input receives focus.
  await expect(card.locator('.target-value-input')).toBeFocused();
  await expect(card.locator('.card-neutral-status')).toBeVisible();

  // When: the reviewer edits the repeated value.
  const save = page.waitForResponse(
    (response) => response.url().includes('/stage-4/overrides') && response.ok(),
  );
  await card.locator('.target-value-input').fill('Reviewed');
  await save;

  // Then: all 60 matching cells change in the exported data.
  const downloadedRows = await downloadCsvRows(page, fileId);
  expect(downloadedRows).toHaveLength(rowCount);
  expect(downloadedRows.every((row) => row.col_a === 'Reviewed')).toBe(true);
});

test('whitespace-significant terms remain distinct', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV where whitespace creates distinct terms
  const fileId = await uploadAndAnalyze(page, fileFixture('whitespace.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {
    0: { col_0001: 'Suggested' },
    1: { col_0001: 'Suggested' },
    2: { col_0001: 'Suggested' },
  });

  // When: the user overrides the whitespace-padded term in row mode
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  await page.click('#settingsButton');
  await page.selectOption('#reviewModeSelect', 'row');
  await page.click('#settingsCloseButton');
  const row = page.locator('.row-mode-row').first();
  const rowCard = row.locator('.row-cell:has(.target-value-input)').first();
  const rowAlignment = await rowCard.evaluate((element) => ({
    currentLeft: element.querySelector('.target-value-input').getBoundingClientRect().left,
    originalLeft: element.querySelector('.original-context-value').getBoundingClientRect().left,
  }));
  expect(Math.abs(rowAlignment.currentLeft - rowAlignment.originalLeft)).toBeLessThan(2);
  await row.locator('.target-value-input').fill('Quux');
  await page.waitForResponse((response) => response.url().includes('/stage-4/overrides') && response.ok());

  // Then: only the whitespace-padded term is overridden
  const rows = await downloadCsvRows(page, fileId);
  expect(rows[0].col_a).toBe('Quux');
  expect(rows[1].col_a).toBe('Quux');
  expect(rows[2].col_a).toBe('Suggested');
});

test('BOM headers do not break overrides', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a BOM-prefixed CSV
  const fileId = await uploadAndAnalyze(page, fileFixture('bom.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Suggested' }, 1: { col_0001: 'Suggested' } });

  // When: an override is applied
  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  }).first();
  await card.locator('.target-value-input').fill('Bar');
  await page.waitForResponse((response) => response.url().includes('/stage-4/overrides') && response.ok());

  // Then: download reflects overrides for all rows
  const rows = await downloadCsvRows(page, fileId);
  expect(rows[0].col_a).toBe('Bar');
  expect(rows[1].col_a).toBe('Bar');
});

test('no-change flow shows empty review state and zero outcome metrics', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with no harmonization changes
  const fileId = await uploadAndAnalyze(page, fileFixture('no-change.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {});

  // When: review is opened
  await page.goto(`/stage-4?file_id=${fileId}`);
  await expect(page.locator('.review-empty')).toBeVisible();

  // Then: the final certificate reports an explicit zero-change aggregate
  await page.goto(`/stage-5?file_id=${fileId}`);
  await expect(page.locator('.quality-certificate')).toBeVisible();
  await expect(page.locator('[data-change-total="ai"]')).toHaveText('0 by AI');
  await expect(page.locator('[data-change-total="you"]')).toHaveText('0 by you');
  await expect(page.locator('[data-change-total="cells"]')).toHaveText('· 0 cells changed');
});

test('Stage 5 aggregates change impact and keeps filters keyboard accessible', async ({ page }) => {
  // Given a review with two warnings and both automated and manual changes.
  const fileId = '0123456789abcdef0123456789abcdef';
  const history = [{
    value: 'Bad',
    source: 'original',
    action: null,
    timestamp: null,
    review_status: 'needs_attention',
  }];
  await page.route('**/stage-5/review', async (route) => {
    await fulfillReview(route, {
        history_available: true,
        dataset: {
          filename: 'attention.csv',
          tabular_format: 'csv',
          data_model_key: 'gc',
          external_version_number: '11.0.4',
        },
        column_summaries: [
          {
            column: 'diagnosis',
            column_key: 'col_0000',
            output_column_index: 0,
            distinct_terms: 3,
            changed_distinct_values: 2,
            total_rows: 3,
            changed_rows: 2,
            reviewer_edited_rows: 1,
            non_conformant_values: 1,
            review_status: 'needs_attention',
            ai_changes: 1,
            manual_changes: 1,
            unchanged: 1,
          },
          {
            column: 'gender',
            column_key: 'col_0001',
            output_column_index: 1,
            distinct_terms: 1,
            changed_distinct_values: 1,
            total_rows: 3,
            changed_rows: 3,
            reviewer_edited_rows: 0,
            non_conformant_values: 0,
            review_status: 'clear',
            ai_changes: 1,
            manual_changes: 0,
            unchanged: 0,
          },
        ],
        term_mappings: [
          {
            column: 'diagnosis', column_key: 'col_0000', output_column_index: 0,
            original_value: 'Bad', final_value: 'Bad', is_changed: false,
            final_value_source: 'source', review_status: 'needs_attention', row_count: 1,
            history,
          },
          {
            column: 'diagnosis', column_key: 'col_0000', output_column_index: 0,
            original_value: 'A', final_value: 'B', is_changed: true,
            final_value_source: 'data_chord', review_status: 'clear', row_count: 1,
            history: [],
          },
          {
            column: 'diagnosis', column_key: 'col_0000', output_column_index: 0,
            original_value: 'C', final_value: 'D', is_changed: true,
            final_value_source: 'reviewer', review_status: 'clear', row_count: 1,
            history: [],
          },
        ],
        non_conformant_items: [
          {
            column: 'diagnosis', column_key: 'col_0000', output_column_index: 0, value: 'Bad', original: 'Bad',
          },
          {
            column: 'diagnosis', column_key: 'col_0001', output_column_index: 1, value: 'Worse', original: 'Worse',
          },
        ],
    });
  });

  // When the reviewer opens the summary.
  await page.goto(`/stage-5?file_id=${fileId}`);
  // Then the warning identifies each column and the filters expose the matching changes.
  const warning = page.locator('#conformanceWarningDialog');
  await expect(warning).toBeVisible();
  await expect(warning).toContainText('2 values do not match the permissible value set');
  await expect(warning).toContainText('diagnosis · Column 1');
  await expect(warning).toContainText('diagnosis · Column 2');
  await expect(warning).toContainText('Bad');
  await page.keyboard.press('Escape');
  await expect(warning).toBeVisible();
  await warning.getByRole('button', { name: 'Proceed Anyway' }).click();
  await expect(warning).not.toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/stage-5\\?file_id=${fileId}`));
  await expect(page.getByRole('heading', { level: 1, name: 'attention.csv' })).toBeVisible();
  await expect(page.locator('#datasetMetadata')).toHaveText('gc 11.0.4 · CSV');
  await expect(page.getByRole('button', { name: 'Download data' })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2, name: 'Changes' })).toHaveCount(0);
  const changeDetails = page.getByRole('button', { name: /Change details/ });
  await expect(changeDetails).toHaveAttribute('aria-expanded', 'false');
  await expect(page.locator('[data-change-total="ai"]')).toHaveText('2 by AI');
  await expect(page.locator('[data-change-total="you"]')).toHaveText('1 by you');
  await expect(page.locator('[data-change-total="same"]')).toHaveText('1 unchanged');
  await expect(page.locator('[data-change-total="cells"]')).toHaveText('· 5 cells changed');
  await expect(page.locator('#mappingTitle')).toHaveText('Value details · Select a row to view history');
  const attention = page.getByRole('button', { name: 'Needs attention' });
  await expect(attention).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#changesTableBody tr.needs-attention')).toContainText('Bad');
  await expect(page.locator('#changesTableBody tr')).toHaveCount(1);

  const changed = page.getByRole('button', { name: 'Changed', exact: true });
  await changed.focus();
  await changed.press('Enter');
  await expect(changed).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#changesTableBody tr[data-history-row]')).toHaveCount(2);

  const reviewer = page.getByRole('button', { name: 'Reviewer edits' });
  await reviewer.press('Enter');
  await expect(reviewer).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#changesTableBody tr')).toContainText('C');

  await page.getByRole('button', { name: 'All', exact: true }).press('Enter');
  await expect(page.locator('#changesTableBody tr[data-history-row]')).toHaveCount(3);

  const sortButton = page.getByRole('button', { name: /Source value/ });
  await sortButton.press('Enter');
  await expect(sortButton.locator('xpath=ancestor::th')).toHaveAttribute('aria-sort', 'ascending');

  await page.reload();
  await expect(warning).toBeVisible();
  await page.setViewportSize({ width: 320, height: 640 });
  const returnBox = await warning.getByRole('button', { name: 'Return to Review' }).boundingBox();
  const proceedBox = await warning.getByRole('button', { name: 'Proceed Anyway' }).boundingBox();
  expect(returnBox).not.toBeNull();
  expect(proceedBox).not.toBeNull();
  expect(proceedBox.y).toBeGreaterThan(returnBox.y + returnBox.height);
  expect(Math.max(returnBox.x + returnBox.width, proceedBox.x + proceedBox.width)).toBeLessThanOrEqual(320);
  await warning.getByRole('button', { name: 'Return to Review' }).click();
  await expect(page).toHaveURL(new RegExp(`/stage-4\\?file_id=${fileId}`));
});

const _flowColumn = (index, column, ai, you, same) => ({
  column,
  column_key: `col_${String(index).padStart(4, '0')}`,
  output_column_index: index,
  distinct_terms: ai + you + same,
  changed_distinct_values: ai + you,
  total_rows: (ai + you + same) * 3,
  changed_rows: (ai + you) * 3,
  reviewer_edited_rows: you * 3,
  non_conformant_values: 0,
  review_status: 'clear',
  ai_changes: ai,
  manual_changes: you,
  unchanged: same,
});

const _FLOW_COLUMNS = [
  _flowColumn(0, 'primary_diagnosis', 45, 3, 72),
  _flowColumn(1, 'anatomic_site', 38, 1, 101),
  _flowColumn(2, 'tissue_type', 15, 7, 73),
  _flowColumn(3, 'morphology', 18, 1, 156),
  _flowColumn(4, 'specimen_type', 6, 1, 21),
  _flowColumn(5, 'treatment_type', 5, 0, 55),
  _flowColumn(6, 'race', 4, 0, 8),
  _flowColumn(7, 'ethnicity', 3, 0, 2),
  _flowColumn(8, 'age_at_diagnosis_unit', 1, 0, 2),
  _flowColumn(9, 'empty_column', 0, 0, 0),
];
const _FLOW_FILE_ID = '0123456789abcdef0123456789abcdef';

const _mockFlowSummary = async (page, columns = _FLOW_COLUMNS) => {
  await page.route('**/stage-5/review', async (route) => {
    await fulfillReview(route, {
        history_available: true,
        dataset: { filename: 'flow.csv', tabular_format: 'csv', data_model_key: 'gc', external_version_number: '11.0.4' },
        column_summaries: columns,
        term_mappings: [],
        non_conformant_items: [],
    });
  });
};

const _openChangeDetails = async (page) => {
  const toggle = page.getByRole('button', { name: /Change details/ });
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  return toggle;
};

const _pageBox = (page, selector) => page.evaluate((target) => {
  const { x, y, width, height } = document.querySelector(target).getBoundingClientRect();
  return { x: x + window.scrollX, y: y + window.scrollY, width, height };
}, selector);

/** Page-relative boxes, so a scroll alone never looks like a layout change. */
const _layoutSnapshot = (page) => page.evaluate(() => {
  const box = (selector) => {
    const { x, y, width, height } = document.querySelector(selector).getBoundingClientRect();
    return { x: x + window.scrollX, y: y + window.scrollY, width, height };
  };
  return {
    header: box('.quality-certificate'),
    bottomRow: box('[data-flow-column="8"]'),
    pageWidth: document.documentElement.scrollWidth,
    pageHeight: document.documentElement.scrollHeight,
  };
});

test('Stage 5 change details stay closed until opened and keep the chart out of Tab order when closed', async ({ page }) => {
  await _mockFlowSummary(page);

  // Given: Stage 5 loads a summary with nine columns that have values and one that has none
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = page.getByRole('button', { name: /Change details/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.locator('[data-change-total="ai"]')).toHaveText('135 by AI');
  await expect(page.locator('[data-change-total="you"]')).toHaveText('13 by you');
  await expect(page.locator('[data-change-total="same"]')).toHaveText('490 unchanged');
  await expect(page.locator('[data-change-total="cells"]')).toHaveText('· 444 cells changed');
  await expect(page.locator('#changeFlowBody')).toHaveJSProperty('offsetHeight', 0);

  // When: the reviewer opens the change details from the keyboard
  await toggle.focus();
  await page.keyboard.press('Enter');

  // Then: the chart lists every column with values, sorted by changed count
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  const rows = page.locator('[data-flow-column]');
  await expect(rows).toHaveCount(9);
  const rowLabels = await rows.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('aria-label').split(':')[0]));
  expect(rowLabels).toEqual([
    'primary_diagnosis', 'anatomic_site', 'tissue_type', 'morphology', 'specimen_type',
    'treatment_type', 'race', 'ethnicity', 'age_at_diagnosis_unit',
  ]);
  // Then: the legend takes no focus, so Tab goes straight to the first chart row
  await page.keyboard.press('Tab');
  await expect(rows.first()).toBeFocused();

  // When: the reviewer closes the change details and tabs on from the toggle
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.focus();
  await page.keyboard.press('Tab');

  // Then: focus skips the hidden chart and lands on the first Value details filter
  await expect(page.getByRole('button', { name: 'Needs attention' })).toBeFocused();
});

test('Stage 5 change details hover card shows column counts without moving the page', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 720 });

  // Given: the change details are open, fully drawn, and the bottom row is in view
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  await expect(page.getByRole('button', { name: /Change details/ })).toHaveAttribute('aria-expanded', 'false');
  const closedHeader = await _pageBox(page, '.quality-certificate');
  await _openChangeDetails(page);
  const bottomRow = page.locator('[data-flow-column="8"]');
  // The card hides on scroll, so the bottom row is scrolled into view before the hover,
  // with the pointer parked off the chart so the scroll cannot slide a row under it.
  await page.mouse.move(0, 0);
  await bottomRow.scrollIntoViewIfNeeded();
  await expect(page.locator('#changeFlowReveal rect')).toHaveAttribute('width', /^\d+(\.\d+)?$/);
  await expect.poll(() => page.evaluate(() => {
    const reveal = document.querySelector('#changeFlowReveal rect');
    return reveal.getAttribute('width') === document.querySelector('.change-flow__svg').viewBox.baseVal.width.toString();
  })).toBe(true);
  const card = page.locator('.change-flow-card');
  await expect(card).not.toHaveClass(/is-shown/);
  const beforeHover = await _layoutSnapshot(page);

  // When: the reviewer hovers the bottom chart row
  await bottomRow.hover();

  // Then: the hover card names that column and lists its counts
  await expect(card).toHaveClass(/is-shown/);
  await expect(card.locator('h3')).toHaveText('age_at_diagnosis_unit');
  await expect(card.locator('dt')).toHaveText(['Changed by AI', 'Changed by you', 'Unchanged']);
  await expect(card.locator('dd')).toHaveText(['1', '0', '2']);
  await expect(card.locator('p')).toHaveText('33% of 3 unique values changed');
  // Then: nothing in the card or the chart box scrolls, and the card stays inside the viewport
  const overflowing = await page.evaluate(() => [
    ...document.querySelectorAll('.change-flow-card, .change-flow-card *, .change-flow__chart'),
  ].filter((element) => element.scrollWidth > element.clientWidth || element.scrollHeight > element.clientHeight)
    .map((element) => element.className.baseVal ?? element.className));
  expect(overflowing).toEqual([]);
  const cardBox = await card.boundingBox();
  expect(cardBox.y + cardBox.height).toBeLessThanOrEqual(720);
  expect(cardBox.x + cardBox.width).toBeLessThanOrEqual(1280);
  // Then: the header card, the hovered row, and the page size are unchanged by the hover
  expect(await _layoutSnapshot(page)).toEqual(beforeHover);

  // When: the reviewer moves away and closes the change details
  await page.mouse.move(0, 0);
  await page.getByRole('button', { name: /Change details/ }).click();

  // Then: the header card returns to its closed box and the page width never changed
  await expect.poll(() => _pageBox(page, '.quality-certificate')).toEqual(closedHeader);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(beforeHover.pageWidth);
});

test('Stage 5 change details draw every band at once under reduced motion', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.emulateMedia({ reducedMotion: 'reduce' });

  // Given: Stage 5 is loaded with reduced motion and the change details are closed
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = page.getByRole('button', { name: /Change details/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');

  // When: the reviewer opens the change details, and the reveal is read in the same task
  const reveal = await toggle.evaluate((button) => {
    button.click();
    return {
      clipWidth: document.querySelector('#changeFlowReveal rect').getAttribute('width'),
      chartWidth: String(document.querySelector('.change-flow__svg').viewBox.baseVal.width),
    };
  });

  // Then: the bands are not clipped, so nothing waits on an animation that never runs
  expect(reveal.clipWidth).toBe(reveal.chartWidth);
  const band = page.locator('.change-flow__band').first();
  const point = await band.evaluate((path) => {
    const middle = path.getPointAtLength(path.getTotalLength() * 0.25);
    const screen = new DOMPoint(middle.x, middle.y + 1).matrixTransform(path.getScreenCTM());
    return { x: screen.x, y: screen.y };
  });
  expect(await page.evaluate(({ x, y }) => document.elementFromPoint(x, y)?.classList.contains('change-flow__band'), point)).toBe(true);
});

test('Stage 5 change details keep a focus card on a row that Tab scrolls into view', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 600 });

  // Given: the change details are open and the bottom row is below the fold
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = await _openChangeDetails(page);
  const bottomRow = page.locator('[data-flow-column="8"]');
  const rowTop = await bottomRow.evaluate((row) => row.getBoundingClientRect().top);
  expect(rowTop).toBeGreaterThan(600);

  // When: the reviewer tabs from the toggle through every row to the bottom one, pointer parked off the chart
  await page.mouse.move(0, 0);
  await toggle.focus();
  for (let press = 0; press < 9; press += 1) await page.keyboard.press('Tab');
  await expect(bottomRow).toBeFocused();
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));

  // Then: the page scrolled, and the card stays shown beside the focused row
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  const card = page.locator('.change-flow-card');
  await expect(card).toHaveClass(/is-shown/);
  await expect(card.locator('h3')).toHaveText('age_at_diagnosis_unit');
  await expect(card).toHaveCSS('transform', 'none');
  const rowBox = await bottomRow.boundingBox();
  const cardBox = await card.boundingBox();
  // The card sits at the row's top unless that would push it past the viewport bottom.
  const expectedTop = Math.max(8, Math.min(rowBox.y, 600 - cardBox.height - 8));
  expect(Math.abs(cardBox.y - expectedTop)).toBeLessThanOrEqual(1);
});

test('Stage 5 change details keep keyboard focus and its card when a resize redraws the chart', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 900 });

  // Given: the first chart row has keyboard focus and shows its card
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = await _openChangeDetails(page);
  await page.mouse.move(0, 0);
  await toggle.focus();
  await page.keyboard.press('Tab');
  const firstRow = page.locator('[data-flow-column="0"]');
  await expect(firstRow).toBeFocused();
  const card = page.locator('.change-flow-card');
  await expect(card).toHaveClass(/is-shown/);
  const chartWidth = () => page.locator('.change-flow__svg').evaluate((svg) => svg.viewBox.baseVal.width);
  const wideWidth = await chartWidth();
  const scrollBefore = await page.evaluate(() => window.scrollY);

  // When: the window narrows and the chart redraws at the new width
  await page.setViewportSize({ width: 1100, height: 900 });
  await expect.poll(chartWidth).toBeLessThan(wideWidth);

  // Then: the same row still has focus, the refocus did not scroll the page, and its card is shown again
  await expect(firstRow).toBeFocused();
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore);
  await expect(card).toHaveClass(/is-shown/);
  await expect(card.locator('h3')).toHaveText('primary_diagnosis');
});

test('Stage 5 change details hide the card after a mouse click on a row once the pointer leaves', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 900 });

  // Given: the chart is open and a mouse click on the first row has focused it without a focus ring
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  await _openChangeDetails(page);
  const firstRow = page.locator('[data-flow-column="0"]');
  await firstRow.click();
  await expect(firstRow).toBeFocused();
  expect(await firstRow.evaluate((row) => row.matches(':focus-visible'))).toBe(false);
  const card = page.locator('.change-flow-card');
  await expect(card).toHaveClass(/is-shown/);

  // When: the mouse moves off the chart
  await page.mouse.move(0, 0);

  // Then: no card stays behind for the mouse-focused row
  await expect(card).not.toHaveClass(/is-shown/);
});

test('Stage 5 change details keep the hover card when a click moves focus to another row', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 900 });

  // Given: the chart is open and a mouse click has focused the first row
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  await _openChangeDetails(page);
  await page.locator('[data-flow-column="0"]').click();
  await expect(page.locator('[data-flow-column="0"]')).toBeFocused();

  // When: the reviewer clicks the second row, which blurs the first
  const secondRow = page.locator('[data-flow-column="1"]');
  await secondRow.click();
  await expect(secondRow).toBeFocused();

  // Then: the hover card stays shown for the second row under the pointer
  const card = page.locator('.change-flow-card');
  await expect(card).toHaveClass(/is-shown/);
  await expect(card.locator('h3')).toHaveText('anatomic_site');
});

test('Stage 5 change details continue the draw-in when a resize redraws mid-reveal', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 1280, height: 900 });
  // A fake clock makes the reveal progress depend only on the time this test advances.
  await page.clock.install();
  const reveal = () => page.evaluate(() => ({
    clip: Number(document.querySelector('#changeFlowReveal rect').getAttribute('width')),
    leftX: Number(document.querySelector('#changeFlowNode0 rect').getAttribute('x')),
    width: document.querySelector('.change-flow__svg').viewBox.baseVal.width,
  }));

  // Given: the chart was opened and 270 ms have passed: 150 ms of the 850 ms draw-in after its
  // 120 ms delay, which is about 18% of the time and, with the ease-out, about 44% of the distance
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = page.getByRole('button', { name: /Change details/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await toggle.click();
  const atOpen = await reveal();
  expect(atOpen.clip).toBe(atOpen.leftX);
  await page.clock.runFor(270);

  // When: the window narrows and the debounced redraw runs
  await page.setViewportSize({ width: 1100, height: 900 });
  // Each poll advances the fake clock 100 ms, and the resize observer debounces 80 ms, so the first
  // poll normally redraws. expect.poll backs off (100/250/500/1000 ms), giving about 8 tries in 5 s,
  // but the real limit is tighter: the redraw must land within about 7 polls, before fake time
  // reaches about 970 ms, or the reveal has already finished and the mid-reveal check is meaningless.
  await expect.poll(async () => {
    await page.clock.runFor(100);
    return (await reveal()).width;
  }).toBeLessThan(atOpen.width);

  // Then: the redrawn clip sits between the left nodes and the full width, not snapped to either
  const afterRedraw = await reveal();
  expect(afterRedraw.clip).toBeGreaterThan(afterRedraw.leftX);
  expect(afterRedraw.clip).toBeLessThan(afterRedraw.width);
  // Then: it keeps growing and ends at exactly the full width
  await page.clock.runFor(1000);
  const finished = await reveal();
  expect(finished.clip).toBe(finished.width);
});

test('Stage 5 change details show column names as text, never as markup', async ({ page }) => {
  const hostileName = '<img src=x onerror=window.__x=1>';
  await _mockFlowSummary(page, [_flowColumn(0, hostileName, 2, 1, 3)]);

  // Given: a summary whose only column name is an HTML payload
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  await expect(page.locator('[data-change-total="ai"]')).toHaveText('2 by AI');

  // When: the reviewer opens the chart and hovers that column
  await _openChangeDetails(page);
  const row = page.locator('[data-flow-column="0"]');
  await row.hover();

  // Then: the name appears literally in the row label and card, and no image or script ran
  await expect(row).toHaveAttribute('aria-label', `${hostileName}: 3 of 6 unique values changed, 2 by AI, 1 by you`);
  const card = page.locator('.change-flow-card');
  await expect(card.locator('h3')).toHaveText(hostileName);
  await expect(card.locator('img')).toHaveCount(0);
  await expect(page.locator('#changeFlow img')).toHaveCount(0);
  expect(await page.evaluate(() => window.__x)).toBeUndefined();
});

test('Stage 5 change details scroll sideways only inside the chart on a phone', async ({ page }) => {
  await _mockFlowSummary(page);
  await page.setViewportSize({ width: 400, height: 800 });

  // Given: the header card fits the phone viewport with the change details closed
  await page.goto(`/stage-5?file_id=${_FLOW_FILE_ID}`);
  const toggle = page.getByRole('button', { name: /Change details/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  const header = page.locator('.quality-certificate');
  const headerWidth = await header.evaluate((element) => element.getBoundingClientRect().width);
  // The shared step-instruction tooltip already overhangs a 400px page (html hides it), so the
  // proof is that opening adds nothing to the page width, not that the width equals the viewport.
  const closedPageWidth = await page.evaluate(() => document.documentElement.scrollWidth);

  // When: the reviewer opens the change details
  await toggle.click();
  await expect(page.locator('[data-flow-column]')).toHaveCount(9);

  // Then: the header card keeps its width, the page does not widen, and only the chart box scrolls, sideways
  expect(await header.evaluate((element) => element.getBoundingClientRect().width)).toBe(headerWidth);
  expect(await header.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(closedPageWidth);
  const chart = await page.locator('.change-flow__chart').evaluate((element) => ({
    scrollsSideways: element.scrollWidth > element.clientWidth,
    scrollsDown: element.scrollHeight > element.clientHeight,
  }));
  expect(chart).toEqual({ scrollsSideways: true, scrollsDown: false });
});

test('autosave persists overrides and review settings across reloads', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with changes and review loaded
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Suggested' } });

  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);
  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  }).first();
  const initialSavePromise = page.waitForResponse(
    (response) => response.request().method() === 'POST'
      && response.url().includes('/stage-4/overrides')
      && response.ok(),
  );
  await card.locator('.target-value-input').fill('Persisted');
  const initialSave = await initialSavePromise;
  expect(initialSave.headers().etag).toBeTruthy();

  await page.click('#settingsButton');
  for (const [selector, value] of [
    ['#reviewModeSelect', 'row'],
    ['#sortModeSelect', 'fidelity-asc'],
  ]) {
    const settingsSavePromise = page.waitForResponse(
      (response) => response.request().method() === 'POST'
        && response.url().includes('/stage-4/overrides')
        && response.ok(),
    );
    await page.selectOption(selector, value);
    await settingsSavePromise;
  }
  const checkboxSavePromise = page.waitForResponse(
    (response) => response.request().method() === 'POST'
      && response.url().includes('/stage-4/overrides')
      && response.ok(),
  );
  await page.check('#showUnchangedValues');
  await checkboxSavePromise;
  await page.click('#settingsCloseButton');

  // When: the page is reloaded
  const legacyOverrideReads = [];
  page.on('request', (request) => {
    if (request.method() === 'GET' && request.url().includes('/stage-4/overrides/')) {
      legacyOverrideReads.push(request.url());
    }
  });
  const loadPromise = page.waitForResponse(
    (response) => response.request().method() === 'POST'
      && response.url().includes('/stage-4/rows')
      && response.ok(),
  );
  await page.reload();
  const loaded = await loadPromise;
  await waitForReviewRows(page);

  // Then: the override, settings, and rendered review mode are restored.
  await expect(page.locator('#reviewModeSelect')).toHaveValue('row');
  await expect(page.locator('#sortModeSelect')).toHaveValue('fidelity-asc');
  await expect(page.locator('#showUnchangedValues')).toBeChecked();
  await expect(page.locator('.row-mode-wrapper')).toBeVisible();
  const restoredInput = page.locator('.target-value-input').first();
  await expect(restoredInput).toHaveValue('Persisted');
  const restoredCard = page.locator('.row-mode-wrapper .row-cell').first();
  await expect(restoredCard.locator('.card-header-row .fidelity-indicator')).toBeVisible();
  await expect(restoredCard.locator('.card-header-row .card-column-title')).toBeVisible();
  await expect(restoredCard.locator('.card-body .card-neutral-status')).toBeVisible();
  await expect(restoredCard).not.toHaveClass(/is-nonconformant/);
  await expect(restoredCard.locator('.card-footer .revert-btn')).toBeEnabled();
  const version = loaded.headers().etag;
  expect(version).toBeTruthy();
  expect(legacyOverrideReads).toEqual([]);
  const versionedSavePromise = page.waitForRequest(
    (request) => request.method() === 'POST' && request.url().includes('/stage-4/overrides'),
  );
  const versionedSaveResponsePromise = page.waitForResponse(
    (response) => response.request().method() === 'POST'
      && response.url().includes('/stage-4/overrides')
      && response.ok(),
  );
  await restoredInput.fill('Persisted again');
  const versionedSave = await versionedSavePromise;
  expect(versionedSave.headers()['if-match']).toBe(version);
  await versionedSaveResponsePromise;
});

test('stage 5 advance waits for the latest override save', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with one harmonized term open for review
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Suggested' } });

  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);

  const heldOverrideSaves = [];
  let summaryRequests = 0;
  let legacyConformanceRequests = 0;

  await page.route('**/stage-4/overrides', async (route) => {
    if (route.request().method() === 'POST') {
      heldOverrideSaves.push(route);
      return;
    }
    await route.continue();
  });
  await page.route('**/stage-4/non-conformant/**', async (route) => {
    legacyConformanceRequests += 1;
    await route.continue();
  });
  await page.route('**/stage-5/review', async (route) => {
    summaryRequests += 1;
    await route.continue();
  });

  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  }).first();
  const input = card.locator('.target-value-input');

  // When: the user changes a value, changes it again, then immediately advances
  await input.fill('Female');
  await expect.poll(() => heldOverrideSaves.length).toBe(1);
  await input.fill('Unknown');
  await page.click('#stageFiveButton');

  // Then: Stage 5 does not request its summary before the latest save is written
  await page.waitForTimeout(100);
  expect(summaryRequests).toBe(0);
  expect(legacyConformanceRequests).toBe(0);

  await heldOverrideSaves[0].continue();
  await expect.poll(() => heldOverrideSaves.length).toBe(2);
  const latestPayload = heldOverrideSaves[1].request().postDataJSON();
  const latestHumanValues = Object.values(latestPayload.overrides)
    .flatMap((columns) => Object.values(columns).map((override) => override.human_value));
  expect(latestHumanValues).toContain('Unknown');
  expect(latestHumanValues).not.toContain('Female');
  expect(summaryRequests).toBe(0);
  expect(legacyConformanceRequests).toBe(0);

  await heldOverrideSaves[1].continue();
  await expect.poll(() => summaryRequests).toBe(1);
  expect(legacyConformanceRequests).toBe(0);
});

test('version menu lets the user choose from a long version list', async ({ page }) => {
  /*
   * Given: 20 versions exist for the default data model, exceeding the panel max-height
   * When:  the user opens the data-model popup and clicks the version trigger
   * Then:  all versions remain available, the latest starts selected, and an
   *        older version can be selected.
   */
  await mockDataModelsWithVersionCount(page, 20);
  await mockAnalyze(page);

  await page.goto('/stage-1');
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('basic.csv'));
  await page.locator('#analyzeButton').waitFor({ state: 'visible' });
  await page.waitForFunction(() => !document.querySelector('#analyzeButton')?.disabled);
  await page.click('#analyzeButton');

  await page.locator('.data-model-dialog').waitFor({ state: 'visible' });

  // Negative check: panel hidden before trigger click
  await expect(page.locator('.data-model-dropdown--version .data-model-dropdown-panel')).toBeHidden();

  await page.click('#versionDropdownTrigger');
  await page.locator('.data-model-dropdown--version .data-model-dropdown-panel').waitFor({ state: 'visible' });

  const items = page.locator('.data-model-dropdown--version .data-model-dropdown-item');
  await expect(items).toHaveCount(20);
  await expect(items.first()).toHaveText('11.0.20');
  await expect(items.first()).toHaveAttribute('aria-selected', 'true');
  await page.getByRole('option', { name: '11.0.1', exact: true }).click();
  await expect(page.locator('#versionDropdownTrigger')).toContainText('11.0.1');
});

test('data model menus select models by pointer and keyboard and close on outside click', async ({ page }) => {
  /*
   * Given: the Stage 1 data model popup has two data models and multiple versions
   * When:  the user opens the data model dropdown and the version dropdown
   * Then:  visible selections stay in sync and clicking elsewhere dismisses
   *        the open menu.
   */
  await page.route('**/stage-1/data-models', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          data_model_key: 'alpha',
          label: 'Alpha Model',
          versions: [
            { external_version_number: '11.0.1' },
            { external_version_number: '11.0.3' },
          ],
        },
        {
          data_model_key: 'gc',
          label: 'Genomic Cancer',
          versions: [
            { external_version_number: '11.0.2' },
          ],
        },
      ]),
    });
  });
  await mockAnalyze(page);

  await page.goto('/stage-1');
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('basic.csv'));
  await page.locator('#analyzeButton').waitFor({ state: 'visible' });
  await page.waitForFunction(() => !document.querySelector('#analyzeButton')?.disabled);
  await page.click('#analyzeButton');
  await page.locator('.data-model-dialog').waitFor({ state: 'visible' });

  await expect(page.locator('#dataModelDropdownTrigger')).toContainText('Alpha Model');
  await expect(page.locator('#versionDropdownTrigger')).toContainText('11.0.3');
  await expect(page.locator('.data-model-dropdown--model .data-model-dropdown-panel')).toBeHidden();

  // When: the data model dropdown opens.
  await page.click('#dataModelDropdownTrigger');
  await expect(page.locator('.data-model-dropdown--model .data-model-dropdown-panel')).toBeVisible();
  await expect(page.locator('.data-model-dropdown--model .data-model-dropdown-item')).toHaveCount(2);

  // When: the user clicks elsewhere in the dialog.
  await page.locator('.data-model-dialog-title').click();

  // Then: the open custom dropdown closes.
  await expect(page.locator('.data-model-dropdown--model .data-model-dropdown-panel')).toBeHidden();

  // When: selecting a model through the visible dropdown.
  await page.click('#dataModelDropdownTrigger');
  await page.locator('.data-model-dropdown--model .data-model-dropdown-item[data-value="gc"]').click();

  // Then: the dependent version selection updates.
  await expect(page.locator('#dataModelDropdownTrigger')).toContainText('Genomic Cancer');
  await expect(page.locator('#versionDropdownTrigger')).toContainText('11.0.2');

  // When: a keyboard user changes the custom model dropdown.
  await page.click('#dataModelDropdownTrigger');
  await page.keyboard.press('ArrowUp');
  await page.keyboard.press('Enter');

  // Then: the visible selection and its version update together.
  await expect(page.locator('#dataModelDropdownTrigger')).toContainText('Alpha Model');
  await expect(page.locator('#versionDropdownTrigger')).toContainText('11.0.3');

  // When/Then: the version dropdown also closes when the user clicks off it.
  await page.click('#versionDropdownTrigger');
  await expect(page.locator('.data-model-dropdown--version .data-model-dropdown-panel')).toBeVisible();
  await page.locator('.data-model-dialog-title').click();
  await expect(page.locator('.data-model-dropdown--version .data-model-dropdown-panel')).toBeHidden();
});

test('a retired model selection can be replaced with a current version for the same upload', async ({ page }) => {
  // Given a retired workbook plan and browser storage that keeps another file but rejects a new write.
  await page.goto('/stage-1');
  await page.setInputFiles(AGENT_FILE_INPUT, createWorkbookFixture());
  await page.locator('.workbook-tab[data-sheet-name="Patients"]').click();
  const uploadedSize = await page.locator('#dropzoneFileSize').textContent();
  await page.locator('#analyzeButton').click();
  await page.locator('.data-model-confirm-btn').click();
  await page.waitForURL('**/stage-2?*');
  await expect(page.locator('#mappingRows .mapping-row').first()).toBeVisible();
  const fileId = getFileIdFromUrl(page);
  const statePath = path.join(e2eEnv.DATA_CHORD_WORKFLOW_STORAGE_DIR, 'workflows', fileId, 'json', 'workflow_state.json');
  const plan = JSON.parse(fs.readFileSync(statePath, 'utf8'));
  expect(plan.selected_sheet).toBe('Patients');
  fs.writeFileSync(statePath, JSON.stringify({ ...plan, external_version_number: 'retired' }));
  await page.evaluate(() => {
    sessionStorage.clear();
    sessionStorage.setItem('currentFileSession', JSON.stringify({
      file_id: '0'.repeat(32),
      original_name: 'different-upload.csv',
      selected_sheet: 'Patients',
      dataset_shape: { sheet_name: 'Patients', rows: 99, columns: 10 },
    }));
    sessionStorage.setItem('maxReachedStage', 'review');
  });
  const otherFile = await page.evaluate(() => sessionStorage.getItem('currentFileSession'));
  await page.addInitScript(() => {
    if (!new URLSearchParams(location.search).has('reselect_model')) return;
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      if (key === 'currentFileSession') {
        Storage.prototype.setItem = setItem;
        throw new Error('Session storage is full');
      }
      return setItem.call(this, key, value);
    };
  });
  // When the user opens the retired workflow and refreshes the recovery page.
  await page.goto(`/stage-2?file_id=${fileId}`);
  await expect(page.locator('#statusMessage')).toContainText('The previous model version is no longer available');
  await page.reload();

  // Then the same workbook and worksheet remain available even though storage refused the write.
  await expect(page.locator('#statusMessage')).toContainText('The previous model version is no longer available');
  await expect(page.locator('#dropzoneFileName')).toHaveText('workbook.xlsx');
  await expect(page.locator('#dropzoneFileSize')).toHaveText(uploadedSize);
  await expect(page.locator('#stepInstructionFile .step-instruction-file-name')).toHaveText('workbook.xlsx');
  await expect(page.locator('[data-stage="upload"] .step-link')).toHaveAttribute('href', `/stage-1?file_id=${fileId}&reselect_model=true`);
  await expect(page.locator('.workbook-tab[data-sheet-name="Patients"]')).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('[data-stage="review"] .step-link')).toHaveAttribute('aria-disabled', 'true');
  // When the user chooses the current version from the catalog.
  await page.locator('#analyzeButton').click();
  await expect(page.locator('#versionDropdownTrigger')).toHaveText('11.0.4');
  await page.locator('.data-model-confirm-btn').click();

  // Then the new plan uses the current version and the same uploaded file and worksheet.
  await expect(page).toHaveURL(
    `/stage-2?file_id=${fileId}&data_model_key=gc&external_version_number=11.0.4`,
  );
  const recovered = JSON.parse(fs.readFileSync(statePath, 'utf8'));
  expect(recovered.external_version_number).toBe('11.0.4');
  expect(recovered.selected_sheet).toBe('Patients');
  expect(await page.evaluate(() => sessionStorage.getItem('currentFileSession'))).toBe(otherFile);
});

test('model recovery keeps completed results reachable for the same plan', async ({ page }) => {
  // Given a completed workflow with a known job ID.
  const fileId = await uploadAndAnalyzeReal(page, fileFixture('restore-original.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled({ timeout: 20_000 });
  await page.locator('#reviewButton').click();
  await page.waitForURL(/\/stage-4/);
  await waitForReviewRows(page);
  const jobId = new URL(page.url()).searchParams.get('job_id');
  expect(jobId).toBeTruthy();

  // When the user follows the model recovery link for that workflow.
  await page.goto(`/stage-1?file_id=${fileId}&reselect_model=true`);
  await expect(page.locator('#statusMessage')).toContainText('The previous model version is no longer available');

  // Then the tracker still links to completed results and Map requires a new analysis.
  await expect(page.locator('[data-stage="mapping"] .step-link')).toHaveAttribute('aria-disabled', 'true');
  await expect(page.locator('#analyzeButton')).toBeEnabled();
  await expect(page.locator('[data-stage="verify"] .step-link')).toHaveAttribute(
    'href', `/stage-4?file_id=${fileId}&job_id=${jobId}`,
  );
  const review = page.locator('[data-stage="review"] .step-link');
  await expect(review).toHaveAttribute('href', `/stage-5?file_id=${fileId}&job_id=${jobId}`);
  await review.click();
  await expect(page).toHaveURL(`/stage-5?file_id=${fileId}&job_id=${jobId}`);
});

test('the model picker refreshes after a version is retired during selection', async ({ page }) => {
  // Given the picker loaded before the catalog retired its initially advertised version.
  let listedVersion = 'retired';
  await page.route('**/stage-1/data-models', route => route.fulfill({
    json: [{ data_model_key: 'gc', label: 'General Commons', versions: [{ external_version_number: listedVersion }] }],
  }));
  await page.goto('/stage-1');
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('basic.csv'));
  await page.locator('#analyzeButton').click();
  await expect(page.locator('#versionDropdownTrigger')).toHaveText('retired');
  listedVersion = '11.0.4';

  // When the user submits the retired version and is prompted to choose again.
  await page.locator('.data-model-confirm-btn').click();
  await expect(page.locator('#statusMessage')).toContainText('Choose a current version');
  await page.locator('#analyzeButton').click();

  // Then the picker shows the current version without a page reload.
  await expect(page.locator('#versionDropdownTrigger')).toHaveText('11.0.4');
});

test('refresh keeps a replacement upload after retired model recovery', async ({ page }) => {
  // Given an upload was recovered and then replaced with another file.
  await page.goto('/stage-1');
  const uploaded = page.waitForResponse(response => response.url().endsWith('/stage-1/upload'));
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('basic.csv'));
  const { file_id: fileId } = await (await uploaded).json();
  await expect(page.locator('#analyzeButton')).toBeEnabled();
  await page.goto(`/stage-2?file_id=${fileId}&data_model_key=gc&external_version_number=retired`);
  await expect(page.locator('#statusMessage')).toContainText('The previous model version is no longer available');
  const replacementUpload = page.waitForResponse(response => response.url().endsWith('/stage-1/upload'));
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('multi-column.csv'));
  const { file_id: replacementId } = await (await replacementUpload).json();
  expect(replacementId).not.toBe(fileId);
  await expect(page.locator('#dropzoneFileName')).toHaveText('multi-column.csv');
  await expect(page.locator('#analyzeButton')).toBeEnabled();

  // When the user refreshes the upload page.
  await page.reload();

  // Then the URL and upload widget still identify the replacement.
  await expect(page).toHaveURL(`/stage-1?file_id=${replacementId}`);
  await expect(page.locator('#dropzoneFileName')).toHaveText('multi-column.csv');
  await expect(page.locator('#analyzeButton')).toBeEnabled();
});

test('error handling: wrong file type and oversize upload', async ({ page }, testInfo) => {
  await mockDataModels(page);

  // Given: a non-CSV file is uploaded
  await page.goto('/stage-1');
  await expect(page.locator('#statusMessage')).toBeEmpty();
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('not-csv.json'));

  // Then: upload error is shown
  await expect(page.locator('#statusMessage')).toContainText(/Only CSV|Unsupported|Upload failed/i);

  // Given: a CSV exceeds the upload limit.
  const oversizedPath = testInfo.outputPath('oversized.csv');
  fs.mkdirSync(path.dirname(oversizedPath), { recursive: true });
  const largeContent = 'col_a\n' + 'x'.repeat(26 * 1024 * 1024);
  fs.writeFileSync(oversizedPath, largeContent);

  // When: the oversized file is uploaded.
  await page.setInputFiles(AGENT_FILE_INPUT, oversizedPath);

  // Then: the user sees the size error.
  await expect(page.locator('#statusMessage')).toContainText(/exceeds|too large|Upload failed/i);
});

test('Stage 1 shows generic analyze errors for structured API failures', async ({ page }) => {
  await mockDataModels(page);
  await page.route('**/stage-1/analyze', async (route) => {
    await route.fulfill({
      status: 422,
      contentType: 'application/json',
      headers: { 'X-Request-ID': 'server-request-123' },
      body: JSON.stringify({
        detail: [
          {
            loc: ['body', 'external_version_number'],
            msg: 'Field required',
            type: 'missing',
          },
        ],
      }),
    });
  });

  // Given: a file has uploaded successfully and the user starts mapping
  await page.goto('/stage-1');
  await page.setInputFiles('#fileInput', fileFixture('basic.csv'));
  await page.locator('#analyzeButton').waitFor({ state: 'visible' });
  await page.waitForFunction(() => !document.querySelector('#analyzeButton')?.disabled);
  await page.click('#analyzeButton');
  await page.locator('.data-model-confirm-btn').click();

  // Then: the user gets a stable message without backend validation details
  await expect(page.locator('#statusMessage')).toContainText(
    "We couldn't start mapping for this file. Please refresh the page and try again.",
  );
  await expect(page.locator('#statusMessage')).not.toContainText('[object Object]');
  await expect(page.locator('#statusMessage')).not.toContainText('external_version_number');
  await expect(page.locator('#statusMessage')).not.toContainText('Field required');
});

test('Stage 1 shows upload progress and keeps the Map button disabled until upload completes', async ({ page }) => {
  await mockDataModels(page);
  let releaseUpload;
  const uploadCanFinish = new Promise((resolve) => {
    releaseUpload = resolve;
  });
  let markUploadStarted;
  const uploadStarted = new Promise((resolve) => {
    markUploadStarted = resolve;
  });
  await page.route('**/stage-1/upload', async (route) => {
    markUploadStarted();
    await uploadCanFinish;
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify({
        file_id: 'abcdef0123456789abcdef0123456789',
        file_name: 'basic.csv',
        verification: {
          sha256: createHash('sha256').update(fs.readFileSync(fileFixture('basic.csv'))).digest('hex'),
          size_bytes: fs.readFileSync(fileFixture('basic.csv')).length,
        },
        human_size: '24 B',
        content_type: 'text/csv',
        uploaded_at: '2026-05-20T18:00:00Z',
        tabular_format: 'csv',
        sheet_names: [],
        selected_sheet: null,
        sheet_previews: {},
      }),
    });
  });

  // Given: the upload page has no file yet
  await page.goto('/stage-1');
  await expect(page.locator('#analyzeButton')).toBeVisible();
  await expect(page.locator('#analyzeButton')).toBeDisabled();
  await expect(page.locator('#dropzoneUploading')).toBeHidden();

  // When: the user selects a file and upload is still in flight
  await page.setInputFiles(AGENT_FILE_INPUT, fileFixture('basic.csv'));
  await uploadStarted;

  // Then: the blocking upload indicator is visible and the action remains disabled
  await expect(page.locator('#dropzoneUploading')).toBeVisible();
  await expect(page.locator('#dropzoneUploading')).toContainText('Please wait while your file is uploaded');
  await expect(page.locator('#analyzeButton')).toBeDisabled();
  await expect(page.locator('#uploadingFileName')).toHaveText('basic.csv');

  // When: upload completes
  releaseUpload();

  // Then: the normal uploaded state returns and the action is enabled
  await expect(page.locator('#dropzoneFileStatus')).toHaveText('Uploaded');
  await expect(page.locator('#dropzoneUploading')).toBeHidden();
  await expect(page.locator('#analyzeButton')).toBeEnabled();
});

test('harmonization failure keeps mapping choices available for retry', async ({ page }) => {
  await mockHarmonizeFailure(page);

  // Given: a CSV is uploaded and analyzed
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));

  // When: harmonize fails
  await page.locator('#harmonizeButton').click();

  // Then: Stage 2 keeps the user with their choices and shows a retryable error.
  await expect(page).toHaveURL(/\/stage-2/);
  await expect(page.locator('#harmonizeError')).toBeVisible();
  await expect(page.locator('#harmonizeError')).toContainText('Unable to start harmonization');
  await expect(page.locator('#harmonizeButton')).toBeEnabled();
});

test('multi-file isolation: overrides on one file do not affect another', async ({ page, context }) => {
  await mockHarmonizeSuccess(page);

  // Given: two files uploaded and harmonized
  const fileA = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileA, { 0: { col_0001: 'Suggested' } });

  const pageB = await context.newPage();
  await mockHarmonizeSuccess(pageB);
  const fileB = await uploadAndAnalyze(pageB, fileFixture('basic.csv'));
  await clickHarmonize(pageB);
  await expect(pageB.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileB, { 0: { col_0001: 'Suggested' } });

  // When: an override is applied to file A
  await page.goto(`/stage-4?file_id=${fileA}`);
  await waitForReviewRows(page);
  const card = page.locator('.column-mode-grid .row-cell', {
    has: page.locator('.original-context-value', { hasText: 'Foo' }),
  }).first();
  await card.locator('.target-value-input').fill('OnlyA');
  await page.waitForResponse((response) => response.url().includes('/stage-4/overrides') && response.ok());

  // Then: file B download remains unchanged
  const rows = await downloadCsvRows(pageB, fileB);
  expect(rows[0].col_a).toBe('Suggested');
});

test('stage navigation links go to correct stages', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: review page is open
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {});
  await page.goto(`/stage-4?file_id=${fileId}`);

  // When: user clicks the upload step in the tracker
  await page.click('.progress-track .step[data-stage="upload"]');

  // Then: navigates to Stage 1
  await page.waitForURL(/\/stage-1/);
});

test('Stage 4 keeps the workflow id when Review is clicked before rows load', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a completed workflow whose Stage 4 rows request is still pending
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {});

  let releaseRows;
  const rowsMayComplete = new Promise((resolve) => { releaseRows = resolve; });
  let rowsRequestStarted;
  const rowsStarted = new Promise((resolve) => { rowsRequestStarted = resolve; });
  await page.route('**/stage-4/rows', async (route) => {
    rowsRequestStarted();
    await rowsMayComplete;
    await route.continue().catch(() => {});
  });

  await page.goto(`/stage-4?file_id=${fileId}`);
  await rowsStarted;
  const reviewLink = page.locator('.progress-track .step[data-stage="review"] .step-link');
  await expect(reviewLink).toHaveAttribute('href', `/stage-5?file_id=${fileId}`);

  // When: the user clicks Review before the Stage 4 rows request completes
  const summaryRequestPromise = page.waitForRequest('**/stage-5/review');
  await reviewLink.click();
  const summaryRequest = await summaryRequestPromise;
  releaseRows();

  // Then: Stage 5 requests and renders the same workflow
  const stageFiveUrl = new URL(page.url());
  expect(stageFiveUrl.pathname).toBe('/stage-5');
  expect(stageFiveUrl.searchParams.get('file_id')).toBe(fileId);
  expect(summaryRequest.postDataJSON()).toEqual({ file_id: fileId });
  await expect(page.locator('#certificateTitle')).toHaveText('basic.csv');
  await expect(page.locator('.change-flow__summary')).toBeVisible();
});

test('Stage 2 locks and Stage 5 is reachable after Stage 3 completes', async ({ page }) => {
  let harmonizeRequests = 0;
  await page.route('**/stage-3/harmonize', async (route) => {
    harmonizeRequests += 1;
    const payload = route.request().postDataJSON?.() ?? {};
    const fileId = payload.file_id ?? '';
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: `e2e-job-${fileId}`,
        plan_version: payload.plan_version,
        status: 'succeeded',
        detail: 'Harmonization completed.',
        next_stage_url: `/stage-4?file_id=${fileId}&job_id=e2e-job-${fileId}&status=succeeded`,
        job_id_available: true,
        manifest_summary: null,
      }),
    });
  });

  // Given: Stage 3 has completed, but the user has not clicked Verify yet
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  expect(harmonizeRequests).toBe(1);

  seedHarmonization(fileId, {});

  // Then: Stage 4 and Stage 5 are both reachable
  await expect(page.locator('.progress-track .step[data-stage="verify"]')).not.toHaveClass(/unreachable/);
  await expect(page.locator('.progress-track .step[data-stage="review"]')).not.toHaveClass(/unreachable/);

  // And: the user can skip straight to the final review summary
  await page.click('.progress-track .step[data-stage="review"]');
  await page.waitForURL(/\/stage-5/);
  const stageFiveUrl = new URL(page.url());
  expect(stageFiveUrl.searchParams.get('file_id')).toBe(fileId);
  await page.locator('.change-flow__summary').waitFor({ state: 'visible' });

  // And the saved link reloads the same job.
  expect(stageFiveUrl.searchParams.get('job_id')).toBe(`e2e-job-${fileId}`);
  await page.reload();
  await expect(page.locator('.change-flow__summary')).toBeVisible();

  // When: the user goes back to Stage 2
  await page.click('.progress-track .step[data-stage="mapping"]');
  await page.waitForURL(/\/stage-2/);

  // Then: mapping is inspection-only for the completed harmonization
  const stageTwoUrl = new URL(page.url());
  expect(stageTwoUrl.searchParams.get('file_id')).toBe(fileId);
  await expect(page.locator('#mappingLockBanner')).toBeVisible();
  await expect(page.locator('#harmonizeButton')).toContainText('Verify');

  await page.locator('.mapping-row', { hasText: 'col_a' }).click();
  await expect(page.locator('#cdePicker')).toBeDisabled();
  await page.evaluate(() => document.querySelector('#cdePicker')?.click());
  await expect(page.locator('#pickerDropdown')).toHaveCount(0);
  await page.locator('.takeover-btn--close').click();

  // And: continuing returns to verification without rerunning harmonization
  await page.locator('#harmonizeButton').click();
  await page.waitForURL(/\/stage-4/);
  expect(harmonizeRequests).toBe(1);
});

test('Stage 3 resumes a durable job and retries with only the workflow id', async ({ page }) => {
  const currentFileId = '22222222abcdef0022222222abcdef00';
  const durableJobId = 'durable-job';
  let harmonizePayload = null;
  let pollRequests = 0;

  await page.route(`**/stage-3/jobs/${durableJobId}**`, async (route) => {
    pollRequests += 1;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: durableJobId,
        status: 'failed',
        detail: 'Harmonization failed. Please retry.',
        next_stage_url: '/stage-4',
        job_id_available: false,
        manifest_summary: null,
      }),
    });
  });
  await page.route('**/stage-3/harmonize', async (route) => {
    harmonizePayload = route.request().postDataJSON?.() ?? {};
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        job_id: 'retry-job',
        status: 'succeeded',
        detail: 'Harmonization completed.',
        next_stage_url: `/stage-4?file_id=${currentFileId}&job_id=retry-job&status=succeeded`,
        job_id_available: true,
        manifest_summary: null,
      }),
    });
  });

  // Given: only durable workflow and job identity are present in the URL.
  await page.goto(`/stage-3?file_id=${currentFileId}&job_id=${durableJobId}`);

  // Then: Stage 3 polls that durable job without launching another run.
  await expect(page.locator('#stageThreeError')).toBeVisible();
  expect(pollRequests).toBe(1);
  expect(harmonizePayload).toBeNull();

  // When: the user retries the failed durable job.
  await page.locator('#retryButton').click();

  // Then: the retry needs only the workflow id; model and mapping choices stay server-owned.
  await expect(page.locator('#reviewButton')).toBeEnabled();
  expect(harmonizePayload).toEqual({ file_id: currentFileId });
  const verify = page.locator('.progress-tracker [data-stage="verify"] a');
  await expect(verify).toHaveAttribute('href', `/stage-4?file_id=${currentFileId}&job_id=retry-job`);
  await verify.click();
  await expect(page).toHaveURL(new RegExp('job_id=retry-job'));
});

test('column tabs keep each source column and transformation separate', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with changes in multiple columns
  const fileId = await uploadAndAnalyze(page, fileFixture('multi-column.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, {
    0: { col_0001: 'UniqueA', col_0002: 'UniqueB' },
  });

  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);

  const columnPills = page.locator('.batch-progress-item.column-pill');
  await expect(columnPills).toHaveCount(2);

  // When: the reviewer selects the col_a tab.
  await columnPills.filter({ hasText: 'col_a' }).click();
  await waitForReviewRows(page);

  // Then: the values shown belong to col_a.
  await expect(page.locator('.original-context-value')).toContainText(['Foo']);
  await expect(page.locator('.target-value-input')).toHaveValue('UniqueA');

  // When: the reviewer selects the col_b tab.
  await columnPills.filter({ hasText: 'col_b' }).click();
  await waitForReviewRows(page);

  // Then: col_b has its own source value and transformation.
  await expect(page.locator('.original-context-value')).toContainText(['Apple']);
  await expect(page.locator('.target-value-input')).toHaveValue('UniqueB');
});

test('row mode shows all changed cells for each row', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a CSV with changes in multiple columns for the same row
  const fileId = await uploadAndAnalyze(page, fileFixture('multi-column.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  // Row 0 has changes in both col_a and col_b
  seedHarmonization(fileId, {
    0: { col_0001: 'Changed_A', col_0002: 'Changed_B' },
  });

  await page.goto(`/stage-4?file_id=${fileId}`);
  await waitForReviewRows(page);

  // When: switching to row mode
  await page.click('#settingsButton');
  await page.selectOption('#reviewModeSelect', 'row');
  await page.click('#settingsCloseButton');
  await waitForReviewRows(page);

  // Then: the row shows exactly the two changed cells and their outputs.
  const firstRow = page.locator('.row-mode-row').first();
  await expect(firstRow).toBeVisible();
  await expect(firstRow.locator('.row-cell')).toHaveCount(2);
  await expect(firstRow).toContainText('col_a');
  await expect(firstRow).toContainText('col_b');
  const outputs = firstRow.locator('.target-value-input');
  await expect(outputs.nth(0)).toHaveValue('Changed_A');
  await expect(outputs.nth(1)).toHaveValue('Changed_B');
});

test('changing file clears previous session', async ({ page }) => {
  await mockDataModels(page);

  // Given: a file is uploaded
  const fileId1 = await uploadAndAnalyze(page, fileFixture('basic.csv'));

  // When: user clicks change file and uploads another
  await page.goto('/stage-1');
  await page.click('#changeFileButton');
  const fileId2 = await uploadAndAnalyze(page, fileFixture('basic.csv'));

  // Then: new file has different ID (fresh session)
  expect(fileId2).not.toBe(fileId1);
});

test('history dialog separates current output from accessible decision history', async ({ page }) => {
  await mockHarmonizeSuccess(page);

  // Given: a file with harmonization changes
  const fileId = await uploadAndAnalyze(page, fileFixture('basic.csv'));
  await clickHarmonize(page);
  await expect(page.locator('#reviewButton')).toBeEnabled();
  seedHarmonization(fileId, { 0: { col_0001: 'Changed Value' } });
  await page.route('**/stage-5/review', async (route) => {
    const response = await route.fetch();
    const parts = await reviewParts(response);
    const summary = JSON.parse(parts.get('summary'));
    for (const mapping of summary.term_mappings) {
      mapping.history.push({
        value: mapping.final_value,
        source: 'user',
        action: 'clear',
        timestamp: null,
        review_status: 'not_checked',
      });
    }
    await fulfillReview(route, summary, parts.get('download'));
  });

  // Navigate to Stage 5
  await page.goto(`/stage-5?file_id=${fileId}`);
  await expect(page.locator('.quality-certificate')).toBeVisible();
  const historyRow = page.locator('#changesTableBody tr[data-history-row]').first();
  await expect(historyRow).toBeVisible();
  await expect(page.getByRole('button', { name: 'View history' })).toHaveCount(0);

  // When: the keyboard reviewer opens history from the value row itself
  await historyRow.focus();
  await historyRow.press('Enter');
  const dialog = page.getByRole('dialog', { name: 'Current Output and Decision History' });
  await expect(dialog).toBeVisible();

  // Then: current output is separate from the historical event list
  await expect(dialog.locator('.history-current')).toContainText('Current output');
  await expect(dialog.locator('.history-timeline')).toBeVisible();

  const originalStep = dialog.locator('.history-step[data-source="original"]');
  await expect(originalStep).toContainText('Source value');
  const aiStep = dialog.locator('.history-step[data-source="ai"]');
  await expect(aiStep).toContainText('Data Chord');
  const clearStep = dialog.locator('.history-step[data-source="user"]');
  await expect(clearStep).toContainText('Reviewer cleared the choice');

  // Closing returns focus to the row that opened the dialog.
  await dialog.getByRole('button', { name: 'Close' }).click();
  await expect(dialog).toBeHidden();
  await expect(historyRow).toBeFocused();
});
