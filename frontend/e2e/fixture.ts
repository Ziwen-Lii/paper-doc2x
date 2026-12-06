import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, type Page, type TestInfo } from '@playwright/test';

const repository = fileURLToPath(new URL('../../', import.meta.url));
export const python = resolve(repository, '.venv/bin/python');
export const leftParagraph = 'Left column opens with a substantive description';
export const continuedParagraph = 'across the next page without losing the original meaning.';
export const canvasSelector = 'canvas[data-visible-canvas]';
export const readyCanvasSelector = `${canvasSelector}[data-render-state="ready"]`;

export async function upload(page: Page, testInfo: TestInfo, pages: number): Promise<void> {
  await page.goto('/');
  const path = testInfo.outputPath(`academic-${pages}-pages.pdf`);
  mkdirSync(dirname(path), { recursive: true });
  execFileSync(python, ['-m', 'backend.tests.pdf_fixture', path, '--pages', String(pages)], {
    cwd: repository,
  });
  const uploaded = page.waitForResponse(
    (response) => response.url().endsWith('/api/docs/upload') && response.request().method() === 'POST',
  );
  await page.getByLabel('上传 PDF', { exact: true }).setInputFiles(path);
  expect((await uploaded).status()).toBe(202);
  await expect(page.getByTestId('workbench')).toBeVisible();
  await expect(page.getByTestId('bilingual-block').filter({ hasText: leftParagraph }).first()).toBeVisible();
}

export function pdfPage(page: Page, number: number) {
  return page.locator(`[data-pdf-page="${number}"]`);
}
