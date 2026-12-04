import AdmZip from 'adm-zip';
import { test, expect } from '@playwright/test';

import {
  clickHarmonize,
  fileFixture,
  uploadAndAnalyzeReal,
} from './utils.mjs';

// Real jobs share the local server's harmonization slots.
test.describe.configure({ mode: 'default' });

const zipEntry = (zip, suffix) => {
  const entry = zip.getEntries().find((item) => item.entryName.endsWith(suffix));
  if (!entry) throw new Error(`No ${suffix} in the download`);
  return entry.getData().toString('utf-8');
};

const csvTable = (content) => content.trim().split(/\r?\n/).map((line) => line.split(','));

test('segmentation: split a column in Stage 2, review a derived cell, and download', async ({ page }) => {
  // Given: an analyzed upload whose tumor_stage column, between record_id and site, holds a stage and a staging system.
  await page.addInitScript(() => {
    Object.defineProperty(window, 'stageTwoConfig', {
      configurable: true,
      get: () => window.__stageTwoConfig,
      set: (value) => {
        const disabled = sessionStorage.getItem('testSegmentationDisabled') === 'true';
        window.__stageTwoConfig = { ...value, segmentationEnabled: value.segmentationEnabled && !disabled };
      },
    });
  });
  const fileId = await uploadAndAnalyzeReal(page, fileFixture('tumor-stage.csv'));
  const sourceRow = page.locator('#mappingRows .mapping-row[data-key="col_0001"]');
  await expect(sourceRow.locator('[data-segment]')).toHaveText('Segment');

  // When: the curator opens the dialog and picks a CDE for each slot.
  await sourceRow.locator('[data-segment]').click();
  const dialog = page.locator('.seg-dialog');
  await expect(dialog.locator('.seg-frame-title')).toHaveText('Example');

  // Then: the dialog is a browser modal, so the page behind it is inert, and a backdrop click does not close it.
  expect(await dialog.evaluate((element) => element.matches(':modal'))).toBe(true);
  await page.mouse.click(4, 4);
  await expect(dialog).toBeVisible();
  // Tab never reaches the page behind; past the last control, focus may leave for the browser's own UI.
  const focusedOutside = [];
  for (let presses = 0; presses < 12; presses += 1) {
    await page.keyboard.press('Tab');
    focusedOutside.push(await dialog.evaluate((element) => {
      const focused = document.activeElement;
      return focused !== document.body && !element.contains(focused);
    }));
  }
  expect(focusedOutside).toEqual(Array(12).fill(false));
  const check = dialog.locator('[data-seg="check"]');
  await expect(check).toBeDisabled();
  await expect(check).toHaveAttribute('title', 'Pick a CDE for each slot');
  await dialog.locator('[data-seg="toggle-slot"][data-index="0"]').click();
  await dialog.locator('[data-seg="pick-cde"][data-cde="clinical_tumor_stage"]').click();
  await expect(dialog.locator('.seg-cb')).toHaveCount(0);
  await dialog.locator('[data-seg="toggle-slot"][data-index="1"]').click();
  await dialog.locator('[data-seg="pick-cde"][data-cde="staging_system"]').hover();
  await expect(dialog.locator('.seg-cb-pvs')).toContainText('AJCC 8th edition');
  await dialog.locator('[data-seg="pick-cde"][data-cde="staging_system"]').click();
  await expect(dialog.locator('.seg-cb')).toHaveCount(0);

  // And: checks three values.
  await expect(check).toHaveText('Check 3 values');
  await check.click();

  // Then: the fake segmenter splits each sample, and a missing part shows a dash.
  const resultRows = dialog.locator('.seg-row:not(.seg-row--head)');
  await expect(resultRows).toHaveCount(3);
  await expect(resultRows.nth(0)).toContainText('IIIA (AJCC 8)');
  await expect(resultRows.nth(0).locator('.seg-cell')).toHaveText(['IIIA', 'AJCC 8']);
  await expect(resultRows.nth(2).locator('.seg-cell')).toHaveText(['IV', '—']);
  await expect(check).toHaveText('Check again');

  // When: the curator fixes one result to its permissible value and applies.
  await dialog.locator('[data-seg="start-fix"]').click();
  await expect(dialog.locator('.seg-hint')).toHaveText(
    'Correct these results or add examples to guide how these values are handled.',
  );
  const systemCell = dialog.locator('.seg-fix-wrap[data-row="r0"][data-field="staging_system"] input');
  await systemCell.fill('8th');
  await dialog.locator('.seg-fix-wrap[data-row="r0"] [data-seg="pick-option"]', { hasText: 'AJCC 8th edition' }).click();
  await expect(systemCell).toHaveValue('AJCC 8th edition');

  // And: adds an example for the value the check did not sample.
  await dialog.locator('[data-seg="add-example"]').click();
  const exampleValue = dialog.locator('.seg-fix-wrap[data-row="a0"][data-field="__value__"]');
  await expect(exampleValue.locator('[data-seg="pick-option"]')).toHaveText(['IIB (AJCC 8)']);
  await exampleValue.locator('[data-seg="pick-option"]').click();
  await dialog.locator('.seg-fix-wrap[data-row="a0"][data-field="clinical_tumor_stage"] input').fill('IIB');
  await dialog.locator('.seg-fix-wrap[data-row="a0"][data-field="staging_system"] input').fill('AJCC 8th edition');
  await dialog.locator('[data-seg="end-fix"]').click();
  await dialog.locator('[data-seg="apply"]').click();

  // Then: the source row shows as segmented, with its derived columns nested under it.
  await expect(dialog).toHaveCount(0);
  await expect(sourceRow.locator('.mapping-row-target')).toHaveText('2 new columns');
  await expect(sourceRow.locator('[data-segment]')).toHaveText('Edit');
  const children = page.locator('.mapping-child-row[data-parent="col_0001"]');
  await expect(children.locator('.mapping-child-col')).toHaveText(['Aclinical_tumor_stage', 'Bstaging_system']);

  // When: the page reloads before harmonizing.
  await page.reload();

  // Then: the segmentation is still there, and Edit restores the slots and the fixed example.
  await expect(children).toHaveCount(2);
  await sourceRow.locator('[data-segment]').click();
  await expect(dialog.locator('[data-seg="toggle-slot"]')).toHaveText([/clinical_tumor_stage/, /staging_system/]);
  await expect(dialog.locator('[data-seg="remove"]')).toBeVisible();
  await dialog.locator('[aria-label="Close"]').click();

  // When the curator saves the segmentation and starting harmonization fails once
  await page.route('**/stage-3/harmonize', (route) => route.fulfill({
    status: 503,
    json: { detail: 'Harmonization is temporarily unavailable.' },
  }), { times: 1 });
  const choicesResponse = page.waitForResponse((response) => response.url().endsWith('/stage-2/choices'));
  await page.locator('#harmonizeButton').click();
  const savedResponse = await choicesResponse;
  await expect(page.locator('#harmonizeError')).toContainText('Harmonization is temporarily unavailable.');

  // Then the segmentation was confirmed even though the job could not start
  expect(savedResponse.ok()).toBeTruthy();
  const saved = savedResponse.request().postDataJSON();
  const { plan_version: confirmedVersion } = await savedResponse.json();
  expect(saved.segmentations).toEqual({
    col_0001: {
      parts: [
        { letter: 'A', cde_key: 'clinical_tumor_stage', output_name: 'clinical_tumor_stage' },
        { letter: 'B', cde_key: 'staging_system', output_name: 'staging_system' },
      ],
      examples: [
        { source_value: 'IIIA (AJCC 8)', parts: { A: 'IIIA', B: 'AJCC 8th edition' } },
        { source_value: 'IIB (AJCC 8)', parts: { A: 'IIB', B: 'AJCC 8th edition' } },
      ],
    },
  });

  // When the curator retries without editing the segmentation
  const retryChoices = page.waitForRequest((request) => request.url().endsWith('/stage-2/choices'));
  await clickHarmonize(page);

  // Then the retry uses the confirmed revision and leaves its segmentation alone
  expect((await retryChoices).postDataJSON()).toEqual({
    file_id: fileId,
    plan_version: confirmedVersion,
    manual_overrides: saved.manual_overrides,
    column_renames: saved.column_renames,
  });
  await expect(page.locator('#reviewButton')).toBeEnabled({ timeout: 15_000 });
  const rowsResponse = page.waitForResponse((response) => response.url().endsWith('/stage-4/rows') && response.ok());
  await page.click('#reviewButton');
  await page.waitForURL(/\/stage-4/);
  const review = await (await rowsResponse).json();

  // Then: Stage 4 reviews the derived columns.
  expect(review.columns.map((column) => column.columnKey)).toEqual(['col_0001~a', 'col_0001~b']);
  await page.waitForFunction(() => document.querySelector('.column-mode-grid') !== null);

  // When: the reviewer overrides the unmatched staging system on a derived cell.
  const derivedCell = page.locator('.row-cell').filter({
    has: page.locator('.original-context-value', { hasText: 'AJCC 7' }),
  });
  await expect(derivedCell).toHaveCount(1);
  const overrideSaved = page.waitForResponse(
    (response) => response.request().method() === 'POST' && response.url().endsWith('/stage-4/overrides'),
  );
  await derivedCell.locator('.pv-combobox-link').click();
  await page.locator('.pv-selection-option[data-value="AJCC 7th edition"]').click();
  expect((await overrideSaved).ok()).toBeTruthy();

  // And: continues to Stage 5 and downloads.
  await page.click('#stageFiveButton');
  await page.waitForURL(/\/stage-5/);
  await expect(page.locator('.quality-certificate')).toBeVisible();
  const download = await page.request.post('/stage-5/download', { data: { file_id: fileId } });
  expect(download.ok()).toBeTruthy();
  const zip = new AdmZip(Buffer.from(await download.body()));

  // Then: the derived columns replace the source column in place, with the fix, the example, and the override.
  expect(csvTable(zipEntry(zip, '.csv'))).toEqual([
    ['record_id', 'clinical_tumor_stage', 'staging_system', 'site'],
    ['R-1', 'IIIA', 'AJCC 8th edition', 'Lung'],
    ['R-2', 'IV', 'AJCC 7th edition', 'Breast'],
    ['R-3', 'IIIA', 'AJCC 8th edition', 'Lung'],
    ['R-4', 'IV', '', 'Heart'],
    ['R-5', 'IIB', 'AJCC 8th edition', 'Skin'],
  ]);

  // And: the mapping audit records the dropped source column, and links each derived column to it.
  const audit = JSON.parse(zipEntry(zip, '_cde_mapping.json'));
  const source = audit.mappings.find((entry) => entry.column_key === 'col_0001');
  expect([source.mapping_source, source.output_column_name ?? null, source.cde_key ?? null, source.source_column_key ?? null])
    .toEqual(['segmented', null, null, null]);
  const derived = audit.mappings
    .filter((entry) => entry.source_column_key)
    .map((entry) => [entry.column_key, entry.source_column_key, entry.cde_key, entry.mapping_source]);
  expect(derived).toEqual([
    ['col_0001~a', 'col_0001', 'clinical_tumor_stage', 'segmented'],
    ['col_0001~b', 'col_0001', 'staging_system', 'segmented'],
  ]);

  // And: the manifest JSON names the derived columns by their keys.
  const manifest = JSON.parse(zipEntry(zip, '_manifest.json'));
  expect([...new Set(manifest.map((row) => row.column_key))].sort()).toEqual(['col_0001~a', 'col_0001~b']);

  // When: Stage 2 boots again from the server, without the browser's saved copy.
  await page.evaluate(() => window.sessionStorage.clear());
  await page.goto(`/stage-2?file_id=${fileId}`);

  // Then: the saved plan still shows the segmentation.
  await expect(sourceRow.locator('.mapping-row-target')).toHaveText('2 new columns');
  await expect(children).toHaveCount(2);

  // When the feature is disabled, the curator edits an ordinary mapping and returns after re-enable
  await page.evaluate(() => {
    // Older browser caches stored an empty confirmed map after a flag-off edit.
    const cached = JSON.parse(sessionStorage.getItem('stage2Payload'));
    sessionStorage.setItem('stage2Payload', JSON.stringify({ ...cached, segmentations: {} }));
    sessionStorage.setItem('testSegmentationDisabled', 'true');
  });
  await page.reload();
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(3);
  await expect(page.locator('[data-segment]')).toHaveCount(0);
  await page.locator('#filterSidebarTrigger').click();
  await page.locator('.fs-rename-toggle').click();
  await page.evaluate(() => sessionStorage.removeItem('testSegmentationDisabled'));
  await page.reload();

  // Then the saved segmentation is visible without clearing the browser's draft mappings
  await expect(children).toHaveCount(2);

  // When the curator removes the last saved segmentation and confirms the mappings
  await sourceRow.locator('[data-segment]').click();
  await dialog.locator('[data-seg="remove"]').click();
  const clearResponse = page.waitForResponse((response) => response.url().endsWith('/stage-2/choices'));
  await clickHarmonize(page);

  // Then the browser explicitly clears the segmentation and the saved plan has none
  const cleared = await clearResponse;
  expect(cleared.ok()).toBeTruthy();
  expect(cleared.request().postDataJSON().segmentations).toEqual({});
  const analysis = await page.request.get(`/stage-1/analysis/${fileId}`);
  expect(analysis.ok()).toBeTruthy();
  expect((await analysis.json()).segmentations).toEqual({});
});

test('segmentation: the Stage 2 page has no Segment button when the flag is off', async ({ page }) => {
  // Given: the Stage 2 page script, with the server config turned off.
  await page.addInitScript(() => {
    Object.defineProperty(window, 'stageTwoConfig', {
      configurable: true,
      get: () => window.__stageTwoConfig,
      set: (value) => { window.__stageTwoConfig = { ...value, segmentationEnabled: false }; },
    });
  });

  // When: an analyzed upload opens in Stage 2.
  await uploadAndAnalyzeReal(page, fileFixture('tumor-stage.csv'));

  // Then: the column rows render, and none has a Segment button.
  await expect(page.locator('#mappingRows .mapping-row')).toHaveCount(3);
  await expect(page.locator('[data-segment]')).toHaveCount(0);
});
