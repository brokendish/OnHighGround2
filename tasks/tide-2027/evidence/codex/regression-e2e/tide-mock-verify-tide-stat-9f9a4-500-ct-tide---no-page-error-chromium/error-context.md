# Instructions

- Following Playwright test failed.
- Explain why, be concise, respect Playwright best practices.
- Provide a snippet of code with the fix, if possible.

# Test info

- Name: tide-mock-verify.spec.js >> tide stations API 500: ct-tide=-, no page error
- Location: e2e/tide-mock-verify.spec.js:104:1

# Error details

```
Error: page.goto: net::ERR_CONNECTION_REFUSED at http://127.0.0.1:8080/live/stream?state=alert&chrome=off&demoNow=2026-06-30T19:42:00%2B09:00
Call log:
  - navigating to "http://127.0.0.1:8080/live/stream?state=alert&chrome=off&demoNow=2026-06-30T19:42:00%2B09:00", waiting until "domcontentloaded"

```

# Test source

```ts
  13  | // 実行時の今日の JST 日付文字列 (records フィルタと合わせる)
  14  | function jstDateStr() {
  15  |   const d = new Date();
  16  |   const jst = new Date(d.getTime() + 9 * 60 * 60 * 1000);
  17  |   return jst.getUTCFullYear() + '-'
  18  |     + String(jst.getUTCMonth() + 1).padStart(2, '0') + '-'
  19  |     + String(jst.getUTCDate()).padStart(2, '0');
  20  | }
  21  | 
  22  | function makeDetail(id, name, lat, lon, todayStr) {
  23  |   return {
  24  |     station_id: id, name, lat, lon, prefecture: '東京都',
  25  |     current_tide_cm: 155,
  26  |     next_high_tide: { time: `${todayStr}T05:38:00+09:00`, tide_cm: 184, remaining_minutes: 240 },
  27  |     next_low_tide:  { time: `${todayStr}T11:42:00+09:00`, tide_cm: 28,  remaining_minutes: 600 },
  28  |     records: [
  29  |       { datetime: `${todayStr}T00:00:00+09:00`, tide_cm: 120, station: id },
  30  |       { datetime: `${todayStr}T06:00:00+09:00`, tide_cm: 184, station: id },
  31  |       { datetime: `${todayStr}T12:00:00+09:00`, tide_cm: 50,  station: id },
  32  |       { datetime: `${todayStr}T18:00:00+09:00`, tide_cm: 170, station: id },
  33  |       { datetime: `${todayStr}T23:00:00+09:00`, tide_cm: 100, station: id },
  34  |     ],
  35  |     extremes: {
  36  |       high_tides: [{ time: `${todayStr}T05:38:00+09:00`, tide_cm: 184 }],
  37  |       low_tides:  [{ time: `${todayStr}T11:42:00+09:00`, tide_cm: 28  }],
  38  |     },
  39  |   };
  40  | }
  41  | 
  42  | // --- 0 地点: 対象なし表示 ---
  43  | test('tide 0 stations: ct-tide=0, no crash', async ({ page }) => {
  44  |   await page.route(TIDE_LIST_ROUTE, route =>
  45  |     route.fulfill({ status: 200, contentType: 'application/json',
  46  |       body: JSON.stringify({ count: 0, stations: [] }) })
  47  |   );
  48  |   const errs = [], perrs = [];
  49  |   page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  50  |   page.on('pageerror', e => perrs.push(e.message));
  51  |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
  52  |   await page.waitForTimeout(2500);
  53  | 
  54  |   // 取得成功・0件 → ct-tide=0 (取得失敗ではないので '-' にならない)
  55  |   await expect(page.locator('#ct-tide')).toHaveText('0');
  56  |   await expect(page.getByTestId('live-stream-panel-tide')).toBeVisible();
  57  |   await expect(page.getByTestId('live-stream-tide-status')).toBeVisible();
  58  |   expect(errs,  'console errors').toEqual([]);
  59  |   expect(perrs, 'page errors').toEqual([]);
  60  | });
  61  | 
  62  | // --- 2 地点実データ: station/testid/curve が表示される ---
  63  | test('tide 2 real stations: shows station names, testids, no crash', async ({ page }) => {
  64  |   const today = jstDateStr();
  65  | 
  66  |   await page.route(TIDE_LIST_ROUTE, route =>
  67  |     route.fulfill({ status: 200, contentType: 'application/json',
  68  |       body: JSON.stringify({ count: 2, stations: [
  69  |         { id: 'MOCK_TOKYO',    name: '東京', lat: 35.65, lon: 139.77, prefecture: '東京都', has_data: true },
  70  |         { id: 'MOCK_YOKOHAMA', name: '横浜', lat: 35.44, lon: 139.64, prefecture: '神奈川県', has_data: true },
  71  |       ]}) })
  72  |   );
  73  |   await page.route(TIDE_DETAIL_ROUTE, route => {
  74  |     const url = route.request().url();
  75  |     const id  = decodeURIComponent(url.split('/').pop());
  76  |     const name = id === 'MOCK_TOKYO' ? '東京' : '横浜';
  77  |     const lat  = id === 'MOCK_TOKYO' ? 35.65  : 35.44;
  78  |     route.fulfill({ status: 200, contentType: 'application/json',
  79  |       body: JSON.stringify(makeDetail(id, name, lat, 139.77, today)) });
  80  |   });
  81  | 
  82  |   const errs = [], perrs = [];
  83  |   page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  84  |   page.on('pageerror', e => perrs.push(e.message));
  85  |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
  86  |   await page.waitForTimeout(2500);
  87  | 
  88  |   // 実データ由来の testid が存在する
  89  |   await expect(page.getByTestId('live-stream-tide-station').first()).toBeVisible();
  90  |   await expect(page.getByTestId('live-stream-tide-station-name').first()).toBeVisible();
  91  |   await expect(page.getByTestId('live-stream-tide-high').first()).toBeVisible();
  92  |   await expect(page.getByTestId('live-stream-tide-low').first()).toBeVisible();
  93  |   await expect(page.getByTestId('live-stream-tide-source').first()).toBeVisible();
  94  |   await expect(page.getByTestId('live-stream-tide-current').first()).toBeVisible();
  95  |   // 実データ: curve が描画される
  96  |   await expect(page.getByTestId('live-stream-tide-curve').first()).toBeAttached();
  97  |   // MVP: 高潮警報ロジック未実装なので ct-tide=0
  98  |   await expect(page.locator('#ct-tide')).toHaveText('0');
  99  |   expect(errs,  'console errors').toEqual([]);
  100 |   expect(perrs, 'page errors').toEqual([]);
  101 | });
  102 | 
  103 | // --- 潮位リスト API 500: ct-tide='-', 画面壊れない ---
  104 | test('tide stations API 500: ct-tide=-, no page error', async ({ page }) => {
  105 |   await page.route(TIDE_LIST_ROUTE, route =>
  106 |     route.fulfill({ status: 500, body: 'Internal Server Error' })
  107 |   );
  108 |   const errs = [], perrs = [];
  109 |   page.on('console', m => {
  110 |     if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errs.push(m.text());
  111 |   });
  112 |   page.on('pageerror', e => perrs.push(e.message));
> 113 |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
      |              ^ Error: page.goto: net::ERR_CONNECTION_REFUSED at http://127.0.0.1:8080/live/stream?state=alert&chrome=off&demoNow=2026-06-30T19:42:00%2B09:00
  114 |   await page.waitForTimeout(2500);
  115 | 
  116 |   await expect(page.locator('#ct-tide')).toHaveText('-');
  117 |   await expect(page.getByTestId('live-stream-panel-tide')).toBeVisible();
  118 |   expect(perrs, 'page errors').toEqual([]);
  119 |   expect(errs,  'JS console errors').toEqual([]);
  120 | });
  121 | 
  122 | // --- 詳細 API 500: 0 地点として graceful degradation ---
  123 | test('tide detail API 500: graceful fallback, no crash', async ({ page }) => {
  124 |   await page.route(TIDE_LIST_ROUTE, route =>
  125 |     route.fulfill({ status: 200, contentType: 'application/json',
  126 |       body: JSON.stringify({ count: 1, stations: [
  127 |         { id: 'MOCK_ST', name: '東京', lat: 35.65, lon: 139.77, prefecture: '東京都', has_data: true },
  128 |       ]}) })
  129 |   );
  130 |   await page.route(TIDE_DETAIL_ROUTE, route =>
  131 |     route.fulfill({ status: 500, body: 'Internal Server Error' })
  132 |   );
  133 |   const errs = [], perrs = [];
  134 |   page.on('console', m => {
  135 |     if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errs.push(m.text());
  136 |   });
  137 |   page.on('pageerror', e => perrs.push(e.message));
  138 |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
  139 |   await page.waitForTimeout(2500);
  140 | 
  141 |   // 詳細がすべて失敗 → 地点0扱い → ct-tide=0 (未取得ではなく空)
  142 |   await expect(page.locator('#ct-tide')).toHaveText('0');
  143 |   await expect(page.getByTestId('live-stream-panel-tide')).toBeVisible();
  144 |   expect(perrs, 'page errors').toEqual([]);
  145 |   expect(errs,  'JS console errors').toEqual([]);
  146 | });
  147 | 
  148 | // --- 不正 JSON: 画面壊れない ---
  149 | test('invalid JSON from tide API causes no page error', async ({ page }) => {
  150 |   await page.route(TIDE_LIST_ROUTE, route =>
  151 |     route.fulfill({ status: 200, body: 'not json {{{' })
  152 |   );
  153 |   const errs = [], perrs = [];
  154 |   page.on('pageerror', e => perrs.push(e.message));
  155 |   page.on('console', m => {
  156 |     if (m.type() === 'error' && !m.text().includes('Failed to load resource')) errs.push(m.text());
  157 |   });
  158 |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
  159 |   await page.waitForTimeout(2500);
  160 |   expect(perrs, 'page errors').toEqual([]);
  161 |   expect(errs,  'console errors').toEqual([]);
  162 | });
  163 | 
  164 | // --- records なし: データなし表示でも画面壊れない ---
  165 | test('tide station with no records: shows データなし SVG, no crash', async ({ page }) => {
  166 |   const today = jstDateStr();
  167 | 
  168 |   await page.route(TIDE_LIST_ROUTE, route =>
  169 |     route.fulfill({ status: 200, contentType: 'application/json',
  170 |       body: JSON.stringify({ count: 1, stations: [
  171 |         { id: 'MOCK_EMPTY', name: '静岡', lat: 34.97, lon: 138.38, prefecture: '静岡県', has_data: true },
  172 |       ]}) })
  173 |   );
  174 |   await page.route(TIDE_DETAIL_ROUTE, route =>
  175 |     route.fulfill({ status: 200, contentType: 'application/json',
  176 |       body: JSON.stringify({
  177 |         station_id: 'MOCK_EMPTY', name: '静岡', lat: 34.97, lon: 138.38, prefecture: '静岡県',
  178 |         current_tide_cm: null,
  179 |         next_high_tide: null, next_low_tide: null,
  180 |         records: [],
  181 |         extremes: { high_tides: [], low_tides: [] },
  182 |       }) })
  183 |   );
  184 |   const errs = [], perrs = [];
  185 |   page.on('pageerror', e => perrs.push(e.message));
  186 |   page.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  187 |   await page.goto(`${BASE}/live/stream?state=alert&chrome=off&demoNow=${DEMO_1942}`, { waitUntil: 'domcontentloaded' });
  188 |   await page.waitForTimeout(2500);
  189 | 
  190 |   // 地点名が表示される
  191 |   await expect(page.getByTestId('live-stream-tide-station-name').first()).toBeVisible();
  192 |   // records なし → 'データなし' SVG が表示される
  193 |   await expect(page.getByTestId('live-stream-panel-tide')).toBeVisible();
  194 |   expect(perrs, 'page errors').toEqual([]);
  195 |   expect(errs,  'console errors').toEqual([]);
  196 | });
  197 | 
```