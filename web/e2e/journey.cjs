// Browser journey through the whole stack: chat → memory commits → hub edit, conflict, promote → webhooks.
// Run against a FRESH stack (it creates commits):  WEB_URL=http://localhost:8080 node web/e2e/journey.cjs /tmp/shots
// Needs Playwright with Chromium (npm i -g playwright && npx playwright install chromium).
const { chromium } = require("playwright");
const path = require("path");

const BASE = process.env.WEB_URL || "http://localhost:5173";
const OUT = process.argv[2] || "/tmp/shots";
const HUB = (process.env.HUB_URL || "http://localhost:8000") + "/api/v1";

const errors = [];
const step = (msg) => console.log(`\n== ${msg}`);
const shot = (page, name) => page.screenshot({ path: path.join(OUT, `${name}.png`) });

async function sendAndWait(page, text) {
  const before = await page.locator(".msg-assistant .bubble:not(.typing)").count();
  await page.getByLabel("Message").fill(text);
  await page.getByLabel("Message").press("Enter");
  await page.waitForFunction(
    (n) => document.querySelectorAll(".msg-assistant .bubble:not(.typing)").length > n && !document.querySelector(".cursor, .typing, .tool-running"),
    before,
    { timeout: 20000 },
  );
  return page.locator(".msg-assistant .bubble").last().innerText();
}

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  // The conflict step provokes a 409 on purpose; the browser logs every non-2xx fetch.
  page.on("console", (m) => m.type() === "error" && !/status of 409/.test(m.text()) && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));

  step("playground loads with the seeded agent");
  await page.goto(`${BASE}/playground`);
  await page.getByText("Chat with assistant").waitFor();
  await page.locator(".ctx-skill").first().waitFor();
  console.log("skills in inspector:", await page.locator(".ctx-skill strong").allInnerTexts());
  await shot(page, "01-playground-empty");

  step("agent writes memory to the hub");
  await page.getByRole("button", { name: "Remember that I prefer short answers" }).click();
  await page.locator(".tool-commit").first().waitFor({ timeout: 20000 });
  await page.waitForFunction(() => !document.querySelector(".typing, .cursor"));
  console.log("assistant:", await page.locator(".msg-assistant .bubble").last().innerText());
  console.log("tool:", await page.locator(".tool-card").first().innerText());
  let reply = await sendAndWait(page, "My name is Ada and I work on payments");
  console.log("assistant:", reply);
  await page.locator(".mem-file").first().waitFor();
  console.log("memory files:", await page.locator(".mem-file summary").allInnerTexts());
  await shot(page, "02-playground-memory");

  step("a new thread recalls memory");
  await page.getByRole("button", { name: "+ New chat" }).click();
  reply = await sendAndWait(page, "hi");
  console.log("assistant (new thread):", reply);
  if (!/Ada/.test(reply)) throw new Error("new thread did not recall the user's name from hub memory");

  step("forget via the suggestion chip");
  await page.getByRole("button", { name: "+ New chat" }).click();
  await page.getByRole("button", { name: "Forget that I prefer short answers" }).click();
  await page.locator(".tool-commit").first().waitFor({ timeout: 20000 });
  await page.waitForFunction(() => !document.querySelector(".typing, .cursor"));
  const prefs = await (await fetch(`${HUB}/repos/default/assistant/files/memories/user/preferences.md`)).json();
  console.log("memory after forget:", JSON.stringify(prefs.content));
  if (/short answers/i.test(prefs.content)) throw new Error("forget did not remove the preference");

  step("tool card commit link opens the commit diff in the hub");
  await page.getByRole("button", { name: "+ New chat" }).click();
  await sendAndWait(page, "remember that I like jazz");
  await page.locator(".tool-commit a").last().click();
  await page.locator(".file-diff").first().waitFor();
  console.log("url:", page.url());
  console.log("diff:", (await page.locator(".diff-view").innerText()).slice(0, 200));
  await shot(page, "03-hub-memory-commit");

  step("hub list");
  await page.goto(`${BASE}/hub`);
  await page.locator(".repo-card").first().waitFor();
  console.log("repos:", await page.locator(".repo-name").allInnerTexts());
  await page.getByLabel("Search").fill("sources");
  await page.getByText("Matches in files").waitFor();
  await shot(page, "04-hub-list-search");

  step("edit AGENTS.md in the browser and commit");
  await page.goto(`${BASE}/hub/default/assistant?path=AGENTS.md`);
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  const editor = page.locator(".cm-content");
  await editor.waitFor();
  await editor.click();
  await page.keyboard.press("ControlOrMeta+End");
  await page.keyboard.type("\n- Always answer in British English.");
  await page.getByLabel("Commit message").fill("Prefer British English");
  await shot(page, "05-hub-edit");
  await page.getByRole("button", { name: "Commit", exact: true }).click();
  await page.locator(".version-bar", { hasText: "Prefer British English" }).waitFor();
  await page.locator(".preview").waitFor();
  console.log("head after edit:", await page.locator(".version-bar").innerText());

  step("concurrent edit → conflict banner");
  await page.getByRole("button", { name: "Edit", exact: true }).click();
  await editor.waitFor();
  await editor.click();
  await page.keyboard.press("ControlOrMeta+End");
  await page.keyboard.type("\n- Use metric units.");
  // someone else commits to the same file meanwhile (e.g. the CLI)
  const cur = await (await fetch(`${HUB}/repos/default/assistant/files/AGENTS.md`)).json();
  const r = await fetch(`${HUB}/repos/default/assistant/commits`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Ctxhub-Actor": "bob" },
    body: JSON.stringify({ files: { "AGENTS.md": { content: cur.content + "\n- Never use emoji.\n" } }, message: "No emoji" }),
  });
  console.log("concurrent commit status:", r.status);
  await page.getByRole("button", { name: "Commit", exact: true }).click();
  await page.locator(".conflict").waitFor();
  console.log("conflict:", (await page.locator(".conflict").innerText()).split("\n").slice(0, 3).join(" | "));
  await page.locator(".conflict .file-diff").first().waitFor();
  await shot(page, "06-hub-conflict");
  await page.getByRole("button", { name: "Discard my edit and reload" }).click();
  await page.locator(".preview").waitFor();

  step("promote latest to staging");
  await page.goto(`${BASE}/hub/default/assistant?tab=environments`);
  await page.locator(".env-card-staging").getByRole("button", { name: "Promote latest" }).click();
  await page.locator(".modal .file-diff").first().waitFor();
  await shot(page, "07-hub-promote");
  await page.locator(".modal").getByRole("button", { name: /^Move staging/ }).click();
  await page.locator(".modal").waitFor({ state: "detached" });
  await page.getByText("Promotion log").waitFor();
  await page.waitForTimeout(300);
  console.log("envs:", (await page.locator(".env-grid").innerText()).replace(/\n+/g, " | "));

  step("history tab");
  await page.goto(`${BASE}/hub/default/assistant?tab=history`);
  await page.locator(".commit-row").first().waitFor();
  console.log("commits:", (await page.locator(".commit-msg").allInnerTexts()).join(" | "));
  await page.locator(".commit-toggle").first().click();
  await page.locator(".commit-detail .file-diff").first().waitFor();
  await shot(page, "08-hub-history");

  step("skill link view");
  await page.goto(`${BASE}/hub/default/assistant?path=skills/research-notes`);
  await page.locator(".link-info").waitFor();
  console.log("link:", await page.locator(".link-info p").innerText());

  step("production thread: pinned instructions, memory still written to latest");
  await page.goto(`${BASE}/playground`);
  await page.getByLabel("Version").selectOption("production");
  await page.locator(".ctx-row").first().waitFor();
  await page.waitForTimeout(500);
  reply = await sendAndWait(page, "remember that I live in Lisbon");
  console.log("assistant (production):", reply);
  const repo = await (await fetch(`${HUB}/repos/default/assistant`)).json();
  const prod = repo.repo.refs.find((x) => x.name === "production").commit_hash;
  const ctxRow = await page.locator(".ctx-row").first().innerText();
  console.log("instructions row:", ctxRow.replace(/\n/g, " "), "production:", prod.slice(0, 8));
  if (!ctxRow.includes(prod.slice(0, 8))) throw new Error("production thread did not use production instructions");
  const mem = await (await fetch(`${HUB}/repos/default/assistant/files/memories/user/preferences.md`)).json();
  console.log("memory on latest:\n" + mem.content);

  step("hub activity feed");
  await page.getByRole("tab", { name: /Hub activity/ }).click();
  await page.locator(".event").first().waitFor();
  console.log("events:", await page.locator(".event").count());
  await shot(page, "09-playground-activity");

  step("webhooks page");
  await page.goto(`${BASE}/webhooks`);
  await page.locator(".hook").first().waitFor();
  await page.getByRole("button", { name: "Deliveries" }).first().click();
  await page.locator(".status-chip").first().waitFor();
  console.log("deliveries:", (await page.locator(".status-chip").allInnerTexts()).slice(0, 5));

  await browser.close();
  console.log("\nconsole errors:", errors.length ? errors : "none");
  if (errors.length) process.exit(1);
})().catch(async (e) => {
  console.error("FAILED:", e);
  console.log("console errors:", errors);
  process.exit(1);
});
