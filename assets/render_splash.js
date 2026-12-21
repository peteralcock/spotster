// Renders assets/splash.html to assets/splash.png (1280x640 at 2x for sharp
// display). Needs Node and Playwright with Chromium:
//   npm i -D playwright && npx playwright install chromium
//   node assets/render_splash.js
const path = require("path");
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 640 }, deviceScaleFactor: 2 });
  await page.goto("file://" + path.join(__dirname, "splash.html"));
  await page.evaluate(() => document.fonts.ready);
  await page.screenshot({ path: path.join(__dirname, "splash.png") });
  await browser.close();
})();
