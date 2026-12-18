'use strict';
// B-T03: 実物の潮位 API（serve.py、時計固定）とブラウザ時計を年越し時刻に合わせて画面を確認する。
const { test, expect } = require('@playwright/test');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M/wHwAEAQH/03PqGQAAAABJRU5ErkJggg==', 'base64');
const CASES = [
  { name: '2026-12-31 23:59', port: 8791, now: '2026-12-31T23:59:00+09:00', cm: '127', first: '2026-12-30' },
  { name: '2027-01-01 00:00', port: 8792, now: '2027-01-01T00:00:00+09:00', cm: '125', first: '2026-12-31' },
];
async function prepare(page, c) {
  await page.clock.setFixedTime(new Date(c.now));
  // 潮位以外の API・外部通信は空で返す（潮位は実物へ通す）
  await page.route(u => u.hostname !== '127.0.0.1', r => (['script', 'stylesheet'].includes(r.request().resourceType())
    ? r.continue() : r.fulfill({ status: 200, contentType: 'image/png', body: PNG })));  // 地図 library の CDN だけ通す
  await page.route(u => u.hostname === '127.0.0.1' && /^\/(api|osrm|tiles)\//.test(u.pathname) && !/^\/api\/(live\/)?tide\//.test(u.pathname),
    r => r.fulfill({ status: 200, contentType: 'application/json', body: '{"count":0,"items":[],"data":[],"areas":[],"times":[]}' }));
}
for (const c of CASES) {
  test(`/live 潮位 popup ${c.name}`, async ({ page }, info) => {
    await prepare(page, c);
    await page.goto(`http://127.0.0.1:${c.port}/live.html`);
    await page.locator('#live-map.leaflet-container').waitFor();
    await page.locator('#toggle-tide').check();
    const marker = page.locator('.leaflet-marker-icon[title="東京"]');
    await expect(marker).toHaveCount(1);
    const [res] = await Promise.all([page.waitForResponse(/\/api\/live\/tide\/stations\/TK$/), marker.dispatchEvent('click')]);
    const body = await res.json();
    expect(body.records[0].datetime.slice(0, 10)).toBe(c.first);
    expect(body.records.length).toBe(72);
    await expect(page.locator('.live-tide-popup-current')).toContainText(c.cm);
    await expect(page.locator('.live-tide-popup-extremes')).toContainText('10:34');
    await expect(page.locator('.live-tide-popup-extremes')).toContainText('163');
    await expect(page.locator('.live-tide-popup-extremes')).toContainText('04:21');
    await expect(page.locator('.live-tide-graph-canvas')).toBeVisible();
    await page.screenshot({ path: info.outputPath('live.png') });
  });
  test(`ナビ本体 潮位カード ${c.name}`, async ({ page }, info) => {
    await prepare(page, c);
    const hourly = [];
    page.on('response', async r => { if (r.url().includes('/api/tide/hourly')) { const b = await r.json(); hourly.push([b.date, b.records.length]); } });
    await page.goto(`http://127.0.0.1:${c.port}/`);
    await expect(page.locator('#lip-tide-card')).toHaveCount(1);
    await page.evaluate(() => _tideUpdate(35.65, 139.77));
    await expect(page.locator('#lip-tide-card-num')).toHaveText(c.cm);
    await expect(page.locator('#lip-tide-card-high-time')).toContainText('10:34');
    await expect(page.locator('#lip-tide-card-high-cm')).toContainText('163');
    await expect(page.locator('#lip-tide-card-low-time')).toContainText('04:21');
    await expect(page.locator('#lip-tide-card-low-cm')).toContainText('95');
    await expect.poll(() => new Set(hourly.map(h => h[0])).size).toBe(3);
    expect(hourly.every(h => h[1] === 24)).toBe(true);
    expect(hourly.map(h => h[0])).toContain('2027-01-01');
    expect(hourly.map(h => h[0])).toContain('2026-12-31');
    await page.screenshot({ path: info.outputPath('nav.png') });
  });
}
