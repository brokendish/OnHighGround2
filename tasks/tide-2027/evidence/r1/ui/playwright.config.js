const path = require('path');
module.exports = { ...require('../../ui/playwright.config.js'), testDir: __dirname, outputDir: process.env.UI_OUT || path.join(require('os').tmpdir(), 'tide-ui-r1') };
