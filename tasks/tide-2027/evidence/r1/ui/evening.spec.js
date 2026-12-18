'use strict';
// R1-04: 2026 年最後の満潮（東京 23:01 / 127cm、修正前のデータには存在しない）が、12-31 18:00 の画面に「次の満潮」として出ること。
const { test, expect } = require('@playwright/test');
const PORT = 8793, NOW = '2026-12-31T18:00:00+09:00';
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAEAQH/03PqGQAAAABJRU5ErkJggg==', 'base64');
test.beforeEach(async ({ page }) => {
  await page.clock.setFixedTime(new Date(NOW));
  await page.route(u => u.hostname !== '127.0.0.1', r => (['script', 'stylesheet'].includes(r.request().resourceType())
    ? r.continue() : r.fulfill({ status: 200, contentType: 'image/png', body: PNG })));
  await page.route(u => u.hostname === '127.0.0.1' && /^\/(api|osrm|tiles)\//.test(u.pathname) && !/^\/api\/(live\/)?tide\//.test(u.pathname),
    r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"count":0,"items":[],"data":[],"areas":[],"times":[]}' }));
});
test('/live 潮位 popup 2026-12-31 18:00', async ({ page }, info) => {
  await page.goto(`http://127.0.0.1:${PORT}/live.html`);
  await page.locator('#live-map.leaflet-container').waitFor();
  await page.locator('#toggle-tide').check();
  await page.locator('.leaflet-marker-icon[title="東京"]').dispatchEvent('click');
  const ex = page.locator('.live-tide-popup-extremes');
  await expect(ex).toContainText('23:01'); await expect(ex).toContainText('127');
  await expect(ex).toContainText('04:21'); await expect(ex).toContainText('95');
  await expect(page.locator('.live-tide-graph-canvas')).toBeVisible();
  await page.screenshot({ path: info.outputPath('live.png') });
});
test('ナビ本体 潮位カード 2026-12-31 18:00', async ({ page }, info) => {
  await page.goto(`http://127.0.0.1:${PORT}/`);
  await expect(page.locator('#lip-tide-card')).toHaveCount(1);
  await page.evaluate(() => _tideUpdate(35.65, 139.77));
  await page.getByText('情報', { exact: true }).first().click();  // カードは「情報」タブの中
  await page.locator('#lip-tide-card').scrollIntoViewIfNeeded();
  await expect(page.locator('#lip-tide-card')).toBeVisible();
  await expect(page.locator('#lip-tide-card-num')).toHaveText('83');
  await expect(page.locator('#lip-tide-card-high-time')).toContainText('23:01');
  await expect(page.locator('#lip-tide-card-high-cm')).toContainText('127');
  await expect(page.locator('#lip-tide-card-low-time')).toContainText('04:21');
  await expect(page.locator('#lip-tide-card-low-cm')).toContainText('95');
  await page.screenshot({ path: info.outputPath('nav.png') });
});
