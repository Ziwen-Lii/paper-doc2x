import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';

import { expect, test } from '@playwright/test';

import { canvasSelector, continuedParagraph, leftParagraph, pdfPage, python, readyCanvasSelector, upload } from './fixture';

const lastOnFirstPage = 'The final sentence on the first page continues';

test('uploads, synchronizes both reader panes, edits and downloads', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await upload(page, testInfo, 2);

  const lastCard = page.getByTestId('bilingual-block').filter({ hasText: lastOnFirstPage });
  const lastId = await lastCard.getAttribute('data-block-id');
  expect(lastId).toBeTruthy();
  const lastOverlay = pdfPage(page, 1).locator(`[data-pdf-overlay="${lastId}"]`);
  await expect(pdfPage(page, 1).locator(readyCanvasSelector)).toBeVisible();
  await lastOverlay.click();
  await expect(lastCard).toHaveAttribute('data-selected', 'true');
  await expect(lastCard).toBeInViewport({ ratio: 0.25 });

  const leftCard = page.getByTestId('bilingual-block').filter({ hasText: leftParagraph }).first();
  const leftId = await leftCard.getAttribute('data-block-id');
  expect(leftId).toBeTruthy();
  const leftOverlay = pdfPage(page, 1).locator(`[data-pdf-overlay="${leftId}"]`);
  await leftCard.click();
  await expect(leftCard).toHaveAttribute('data-selected', 'true');
  await expect(leftOverlay).toHaveAttribute('aria-pressed', 'true');
  await expect(leftOverlay).toBeInViewport({ ratio: 0.25 });
  await expect(lastOverlay).toHaveAttribute('aria-pressed', 'false');

  await page.getByTestId('page-jump-input').fill('2');
  await page.getByTestId('page-jump-submit').click();
  const continuation = page.getByTestId('bilingual-block').filter({ hasText: continuedParagraph });
  const continuationId = await continuation.getAttribute('data-block-id');
  expect(continuationId).toBeTruthy();
  await continuation.click();
  await expect(continuation).toHaveAttribute('data-selected', 'true');
  const continuationOverlay = pdfPage(page, 2).locator(`[data-pdf-overlay="${continuationId}"]`);
  await expect(continuationOverlay).toBeInViewport({ ratio: 0.25 });

  const editedText = '续句保留了原文含义。';
  await continuation.getByTestId('block-edit').click();
  await continuation.getByTestId('block-edit-input').fill(editedText);
  const saved = page.waitForResponse((response) =>
    response.url().endsWith(`/api/blocks/${continuationId}`) && response.request().method() === 'PATCH',
  );
  await continuation.getByTestId('save-block').click();
  const editResponse = await saved;
  expect(editResponse.ok()).toBe(true);
  expect(await editResponse.json()).toMatchObject({ status: 'edited', translated_md: editedText });
  await expect(continuation).toContainText(editedText);
  const workbenchImage = testInfo.outputPath('workbench.png');
  await page.screenshot({ path: workbenchImage });
  await testInfo.attach('workbench', { path: workbenchImage, contentType: 'image/png' });

  await page.getByTestId('export-open').click();
  await page.getByTestId('export-format').selectOption('markdown_zip');
  const downloadEvent = page.waitForEvent('download');
  await page.getByTestId('export-download').click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toMatch(/\.zip$/);
  expect(await download.failure()).toBeNull();
  const path = testInfo.outputPath('workbench-export.zip');
  await download.saveAs(path);
  const markdown = execFileSync(python, [
    '-c', 'import sys, zipfile; sys.stdout.buffer.write(zipfile.ZipFile(sys.argv[1]).read("paper_bilingual.md"))', path,
  ], { encoding: 'utf8' });
  expect(markdown).toContain(continuedParagraph);
  expect(markdown).toContain(editedText);

  // Verify fullscreen immersive reading mode & layout switching.
  await page.getByTestId('fullscreen-open').click();
  await expect(page.getByTestId('workbench')).toHaveClass(/is-fullscreen/);
  await expect(page.getByTestId('fullscreen-dock')).toBeVisible();
  await page.getByTestId('fullscreen-dock').getByRole('button', { name: '专注双语' }).click();
  await expect(page.getByTestId('workbench')).toHaveClass(/wb-fs-reader/);
  await expect(page.getByTestId('reading-pane')).toBeVisible();
  await page.getByTestId('fullscreen-exit').click();
  await expect(page.getByTestId('workbench')).not.toHaveClass(/is-fullscreen/);

  expect(errors).toEqual([]);
});

test('traverses all 100 PDF pages with bounded viewer memory', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await upload(page, testInfo, 100);
  const scroll = page.getByTestId('pdf-scroll');
  await expect(scroll.locator('[data-pdf-page]')).toHaveCount(100);
  await expect(pdfPage(page, 1).locator(readyCanvasSelector)).toBeVisible();

  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Performance.enable');

  async function sample(label: string) {
    const canvas = await scroll.locator(canvasSelector).evaluateAll((elements) => {
      const nodes = elements as HTMLCanvasElement[];
      return { count: nodes.length, rgbaBytes: nodes.reduce((sum, node) => sum + node.width * node.height * 4, 0) };
    });
    const { metrics } = await cdp.send('Performance.getMetrics');
    return { label, ...canvas, jsHeapBytes: metrics.find((metric) => metric.name === 'JSHeapUsedSize')?.value ?? null };
  }

  const samples = [await sample('page 1')];
  for (const number of [8, 24, 40, 56, 72, 88]) {
    const shell = pdfPage(page, number);
    await shell.evaluate((element) => element.scrollIntoView({ block: 'start', behavior: 'instant' }));
    await expect(shell.locator(readyCanvasSelector)).toBeInViewport({ ratio: 0.15 });
    samples.push(await sample(`page ${number}`));
  }

  const traversal = await scroll.evaluate((element) => {
    return new Promise<{ peakCanvasCount: number; peakRgbaBytes: number; frames: number; p95FrameMs: number }>((done) => {
      const viewport = element as HTMLElement;
      const maximum = viewport.scrollHeight - viewport.clientHeight;
      const totalFrames = 144;
      const frameIntervals: number[] = [];
      let previous: number | undefined;
      let frame = 0;
      let peakCanvasCount = 0;
      let peakRgbaBytes = 0;
      const advance = (time: number) => {
        if (previous !== undefined) frameIntervals.push(time - previous);
        previous = time;
        viewport.scrollTop = maximum * frame / totalFrames;
        const active = [...viewport.querySelectorAll<HTMLCanvasElement>('canvas[data-visible-canvas]')];
        peakCanvasCount = Math.max(peakCanvasCount, active.length);
        peakRgbaBytes = Math.max(peakRgbaBytes, active.reduce((sum, canvas) => sum + canvas.width * canvas.height * 4, 0));
        frame += 1;
        if (frame <= totalFrames) {
          requestAnimationFrame(advance);
        } else {
          frameIntervals.sort((a, b) => a - b);
          const p95FrameMs = frameIntervals[Math.floor(frameIntervals.length * 0.95)];
          done({ peakCanvasCount, peakRgbaBytes, frames: frame, p95FrameMs });
        }
      };
      requestAnimationFrame(advance);
    });
  });

  const last = pdfPage(page, 100);
  await expect(last.locator(readyCanvasSelector)).toBeInViewport({ ratio: 0.15 });
  samples.push(await sample('page 100'));
  const lastPageImage = testInfo.outputPath('page-100.png');
  await page.screenshot({ path: lastPageImage });
  await testInfo.attach('page-100', { path: lastPageImage, contentType: 'image/png' });
  await pdfPage(page, 1).evaluate((element) => element.scrollIntoView({ block: 'start', behavior: 'instant' }));
  await expect(pdfPage(page, 1).locator(readyCanvasSelector)).toBeInViewport({ ratio: 0.15 });
  samples.push(await sample('returned to page 1'));

  expect(traversal.frames).toBe(145);
  expect(Math.max(traversal.peakCanvasCount, ...samples.map((entry) => entry.count))).toBeLessThanOrEqual(5);
  expect(Math.max(traversal.peakRgbaBytes, ...samples.map((entry) => entry.rgbaBytes))).toBeLessThan(80 * 1024 * 1024);
  expect(traversal.p95FrameMs).toBeLessThan(100);
  const baseline = samples[0].jsHeapBytes;
  if (baseline !== null) {
    const measured = samples.flatMap((entry) => entry.jsHeapBytes === null ? [] : [entry.jsHeapBytes]);
    expect(Math.max(...measured) - baseline).toBeLessThan(128 * 1024 * 1024);
  }
  expect(errors).toEqual([]);
  const metrics = JSON.stringify({ traversal, samples }, null, 2);
  console.log(metrics);
  const metricsPath = testInfo.outputPath('virtualization-metrics.json');
  writeFileSync(metricsPath, metrics + '\n');
  await testInfo.attach('virtualization-metrics', { path: metricsPath, contentType: 'application/json' });
});
