// Captures the hub screens that journey.cjs does not: repo list, file view, environments, webhooks.
// Run AFTER journey.cjs against the same stack (it needs the demo data):
//   WEB_URL=http://localhost:8080 node web/e2e/screenshots.cjs docs/screenshots
const { chromium } = require("playwright");
const path = require("path");

const BASE = process.env.WEB_URL || "http://localhost:5173";
const OUT = process.argv[2] || "/tmp/shots";
const shot = (page, name) => page.screenshot({ path: path.join(OUT, `${name}.png`) });

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();

  await page.goto(`${BASE}/hub`);
  await page.locator(".repo-card").first().waitFor();
  await shot(page, "11-hub-list");

  await page.goto(`${BASE}/hub/default/assistant?path=AGENTS.md`);
  await page.locator(".preview").waitFor();
  await shot(page, "12-hub-files");

  await page.goto(`${BASE}/hub/default/assistant?tab=environments`);
  await page.getByText("Promotion log").waitFor();
  await shot(page, "13-hub-environments");

  await page.goto(`${BASE}/webhooks`);
  await page.locator(".hook").first().waitFor();
  await page.waitForTimeout(500);
  await shot(page, "14-webhooks");

  await browser.close();
})();
