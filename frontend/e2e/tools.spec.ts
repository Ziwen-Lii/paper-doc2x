import { createServer } from 'node:http';
import { type AddressInfo } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';

import { expect, test } from '@playwright/test';

import { continuedParagraph, leftParagraph, pdfPage, readyCanvasSelector, upload } from './fixture';

test('dragging a PDF region recognizes real local OCR text', async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await upload(page, testInfo, 2);
  const sheet = pdfPage(page, 1);
  await expect(sheet.locator(readyCanvasSelector)).toBeInViewport();
  const card = page.getByTestId('bilingual-block').filter({ hasText: leftParagraph }).first();
  const id = await card.getAttribute('data-block-id');
  expect(id).toBeTruthy();
  const bodyBox = await sheet.locator(`[data-pdf-overlay="${id}"]`).boundingBox();
  const pageBox = await sheet.boundingBox();
  if (!bodyBox || !pageBox) throw new Error('The PDF paragraph and page must both be visible');
  const relative = [
    (bodyBox.x - pageBox.x) / pageBox.width - 0.01,
    (bodyBox.y - pageBox.y) / pageBox.height - 0.006,
    (bodyBox.x + bodyBox.width - pageBox.x) / pageBox.width + 0.01,
    (bodyBox.y + bodyBox.height - pageBox.y) / pageBox.height + 0.006,
  ];

  await page.getByTestId('snip-open').click();
  const regionLayer = sheet.locator('[data-pdf-snip]');
  await expect(regionLayer).toBeVisible();
  const region = await regionLayer.boundingBox();
  if (!region) throw new Error('The PDF snip layer must be visible');
  await page.mouse.move(region.x + relative[0] * region.width, region.y + relative[1] * region.height);
  await page.mouse.down();
  await page.mouse.move(region.x + relative[2] * region.width, region.y + relative[3] * region.height, { steps: 12 });
  await page.mouse.up();

  await page.getByTestId('snip-mode').selectOption('text');
  const returned = page.waitForResponse(
    (response) => response.url().endsWith('/api/tools/snip-ocr') && response.request().method() === 'POST',
  );
  await page.getByTestId('snip-recognize').click();
  const result = await returned;
  expect(result.ok(), await result.text()).toBe(true);
  expect(result.request().postDataJSON()).toMatchObject({ page_no: 1, mode: 'text' });
  const request = result.request().postDataJSON();
  expect(request.normalized_bbox).toHaveLength(4);
  for (let i = 0; i < relative.length; i++) {
    expect(request.normalized_bbox[i]).toBeCloseTo(relative[i], 2);
  }
  const { markdown } = await result.json();
  const recognized = markdown.replace(/\s+/g, ' ');
  expect(recognized).toMatch(/left column opens/i);
  expect(recognized).toMatch(/experimental setup/i);
  await expect(page.getByTestId('snip-result')).toContainText(/left column opens/i);
  expect(errors).toEqual([]);
  await page.screenshot({ path: testInfo.outputPath('ocr-result.png') });
});

test('streamed paper chat citation navigates both panes to the supporting page', async ({ page }, testInfo) => {
  const question = 'On page 2, what continues across the next page without losing the original meaning?';
  const answer = 'The experiment description continues across the page break.';
  const testToken = 'local-chat-fixture-token';
  const received: unknown[] = [];
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));

  const mock = createServer(async (request, response) => {
    if (request.method !== 'POST' || request.url !== '/v1/chat/completions') {
      response.writeHead(404).end();
      return;
    }
    if (request.headers.authorization !== `Bearer ${testToken}`) {
      response.writeHead(401, { 'Content-Type': 'application/json' }).end('{"error":"missing fixture auth"}');
      return;
    }
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    received.push(JSON.parse(Buffer.concat(chunks).toString('utf8')));
    response.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' });
    for (const content of [answer + ' ', '[p.', '2]']) {
      response.write(`data: ${JSON.stringify({ choices: [{ index: 0, delta: { content }, finish_reason: null }] })}\n\n`);
      await delay(25);
    }
    response.end('data: [DONE]\n\n');
  });
  await new Promise<void>((resolve, reject) => {
    mock.once('error', reject);
    mock.listen(0, '127.0.0.1', resolve);
  });

  try {
    const address = mock.address() as AddressInfo;
    const provider = await page.request.post('/api/providers', {
      data: {
        name: 'Local E2E chat', kind: 'openai_compat', is_default: true, concurrency_limit: 1,
        config: { base_url: `http://127.0.0.1:${address.port}/v1`, model: 'fixture-chat', api_key: testToken },
      },
    });
    expect(provider.status()).toBe(201);
    await upload(page, testInfo, 2);
    await expect(pdfPage(page, 1)).toHaveAttribute('data-page-active', 'true');
    await page.getByTestId('chat-open').click();
    await page.getByTestId('chat-question').fill(question);
    const streamed = page.waitForResponse(
      (response) => response.url().endsWith('/api/tools/chat') && response.request().method() === 'POST',
    );
    await page.getByTestId('chat-send').click();
    const stream = await streamed;
    expect(stream.ok()).toBe(true);
    expect(stream.headers()['content-type']).toContain('text/event-stream');

    const citation = page.getByTestId('chat-citation').and(page.locator('[data-page="2"]'));
    await expect(citation).toBeVisible();
    await expect(page.getByText(answer, { exact: false })).toBeVisible();
    expect(received).toHaveLength(1);
    expect(received[0]).toMatchObject({
      model: 'fixture-chat', stream: true,
      messages: expect.arrayContaining([{ role: 'user', content: expect.stringContaining(question) }]),
    });
    expect(JSON.stringify(received[0])).toContain(continuedParagraph);
    await citation.click();

    await expect(pdfPage(page, 2)).toHaveAttribute('data-page-active', 'true');
    await expect(pdfPage(page, 2).locator(readyCanvasSelector)).toBeInViewport();
    await expect(page.getByTestId('reading-pane').getByTestId('bilingual-block').filter({
      hasText: continuedParagraph,
    })).toBeInViewport();
    expect(errors).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath('chat-citation.png') });
  } finally {
    const closing = new Promise<void>((resolve) => mock.close(() => resolve()));
    mock.closeAllConnections();
    await closing;
  }
});
