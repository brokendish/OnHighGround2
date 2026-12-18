const path = require('path');
module.exports = { testDir: __dirname, timeout: 25000, workers: 2, fullyParallel: true, reporter: [['list']],
  outputDir: process.env.UI_OUT || path.join(require('os').tmpdir(), 'tide-ui'),
  use: { headless: true, locale: 'ja-JP', viewport: { width: 1440, height: 900 }, geolocation: { latitude: 35.65, longitude: 139.77 }, permissions: ['geolocation'] } };
