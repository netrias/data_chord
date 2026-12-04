/**
 * Row context popup: the highlighted column comes from the server's column keys.
 */

import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, test } from 'node:test';
import { JSDOM } from 'jsdom';

import { showRowContextPopup } from '../../src/stage_4_review_results/static/row_context_popup.js';

const GLOBAL_NAMES = [
  'window',
  'document',
  'fetch',
  'requestAnimationFrame',
  'HTMLElement',
  'HTMLTableSectionElement',
];

describe('row context popup', () => {
  let dom;

  beforeEach(() => {
    dom = new JSDOM('<!DOCTYPE html><html><body></body></html>', {
      url: 'http://localhost/stage-4',
      pretendToBeVisual: true,
    });
    const dialogPrototype = dom.window.HTMLDialogElement.prototype;
    dialogPrototype.showModal = function showModal() {
      this.setAttribute('open', '');
    };
    dialogPrototype.close = function close() {
      this.removeAttribute('open');
    };
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window);
    globalThis.HTMLElement = dom.window.HTMLElement;
    globalThis.HTMLTableSectionElement = dom.window.HTMLTableSectionElement;
  });

  afterEach(() => {
    dom.window.close();
    for (const name of GLOBAL_NAMES) delete globalThis[name];
  });

  test('highlights the column whose server key matches, not the position named in the key', async () => {
    // Given the server lists column keys that do not follow column positions
    globalThis.fetch = async () => ({
      ok: true,
      json: async () => ({
        headers: ['record_id', 'site', 'diagnosis'],
        column_keys: ['col_0002', 'col_0000', 'col_0001'],
        rows: [['RID-1', 'North', 'Foo']],
      }),
    });

    // When the reviewer opens the row context for key col_0000
    await showRowContextPopup({
      term: 'North',
      columnKey: 'col_0000',
      rowIndices: [0],
      fileId: 'file-1',
    });

    // Then only the "site" header and cell are highlighted
    const dialog = document.querySelector('.row-context-dialog');
    const highlightedHeaders = [...dialog.querySelectorAll('th.row-context-highlight')];
    const highlightedCells = [...dialog.querySelectorAll('td.row-context-highlight')];
    assert.deepEqual(highlightedHeaders.map((cell) => cell.textContent), ['site']);
    assert.deepEqual(highlightedCells.map((cell) => cell.textContent), ['North']);
  });

  test('highlights nothing when the key is not one of the context columns', async () => {
    // Given the server's column keys do not include the requested key
    globalThis.fetch = async () => ({
      ok: true,
      json: async () => ({
        headers: ['record_id', 'diagnosis'],
        column_keys: ['col_0000', 'col_0001'],
        rows: [['RID-1', 'Foo']],
      }),
    });

    // When the reviewer opens the row context for an unknown key
    await showRowContextPopup({
      term: 'Foo',
      columnKey: 'col_0001~a',
      rowIndices: [0],
      fileId: 'file-1',
    });

    // Then the rows render with no highlighted column
    const dialog = document.querySelector('.row-context-dialog');
    assert.equal(dialog.querySelector('[data-virtual-row="0"]')?.textContent.includes('RID-1'), true);
    assert.equal(dialog.querySelectorAll('.row-context-highlight').length, 0);
  });
});
