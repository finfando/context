// Browser journey through the Deep Agent runtime: mounted hub filesystem → memory commit → plan + subagent
// → recall in a new thread → the classic runtime reads the same hub memory.
// Run against a FRESH stack with the deep agent service up (make deepagent, or docker compose):
//   WEB_URL=http://localhost:8080 node web/e2e/deepagent.cjs /tmp/shots
// Needs Playwright with Chromium (npm i -g playwright && npx playwright install chromium).
const { chromium } = require("playwright");
const path = require("path");

const BASE = process.env.WEB_URL || "http://localhost:5173";
const OUT = process.argv[2] || "/tmp/shots";

const errors = [];
const step = (msg) => console.log(`\n== ${msg}`);
const shot = (page, name) => page.screenshot({ path: path.join(OUT, `${name}.png`) });
const settled = () => !document.querySelector(".cursor, .typing, .tool-running");

async function sendAndWait(page, text) {
  const before = await page.locator(".msg-assistant .bubble:not(.typing)").count();
  await page.getByLabel("Message").fill(text);
  await page.getByLabel("Message").press("Enter");
  await page.waitForFunction(
    (n) => document.querySelectorAll(".msg-assistant .bubble:not(.typing)").length > n && !document.querySelector(".cursor, .typing, .tool-running"),
    before,
    { timeout: 30000 },
  );
  return page.locator(".msg-assistant .bubble").last().innerText();
}

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  page.on("pageerror", (e) => errors.push(String(e)));

  step("deep agent runtime loads with the hub mounted as a filesystem");
  await page.goto(`${BASE}/playground?runtime=deepagent`);
  await page.getByText("Chat with assistant").waitFor();
  await page.locator(".mount").first().waitFor();
  console.log("runtime:", await page.locator(".runtime-switch .active").innerText());
  console.log("badge:", await page.locator(".llm-badge").innerText(), "·", await page.locator(".runtime-framework").innerText());
  console.log("mounts:", await page.locator(".mount code").allInnerTexts());
  console.log("subagents:", await page.locator(".ctx-subagents .chip").allInnerTexts());
  await shot(page, "da-01-empty");

  step("a memory file write is a hub commit");
  await page.getByRole("button", { name: "Remember that I prefer short answers" }).click();
  await page.locator(".tool-commit").first().waitFor({ timeout: 30000 });
  await page.waitForFunction(settled);
  console.log("tool:", (await page.locator(".tool-card").first().innerText()).replace(/\s+/g, " "));
  console.log("assistant:", await page.locator(".msg-assistant .bubble").last().innerText());
  await page.locator(".mem-file").first().waitFor();
  console.log("memory files:", await page.locator(".mem-file summary").allInnerTexts());
  await shot(page, "da-02-memory");

  step("plan with todos and delegate to a subagent");
  await page.getByRole("button", { name: "+ New chat" }).click();
  await page.getByRole("button", { name: "Plan a comparison of Postgres and MySQL and delegate the research" }).click();
  await page.locator(".tool-sub").first().waitFor({ timeout: 30000 });
  await page.waitForFunction(settled, null, { timeout: 30000 });
  const tools = await page.locator(".tool-card .tool-name").allInnerTexts();
  console.log("tools:", tools.join(" → "));
  console.log("subagent calls:", (await page.locator(".tool-sub .tool-head").allInnerTexts()).map((t) => t.replace(/\s+/g, " ")));
  const plan = await page.locator(".ctx .todos .todo").allInnerTexts();
  console.log("plan in inspector:", plan);
  if (!tools.includes("task") || !tools.includes("write_todos")) throw new Error("expected write_todos and task calls");
  if (plan.length === 0) throw new Error("plan not shown in the inspector");
  console.log("assistant:", await page.locator(".msg-assistant .bubble").last().innerText());
  await shot(page, "da-03-plan");

  step("the plan survives a reload (rebuilt from the transcript)");
  await page.reload();
  await page.locator(".ctx .todos .todo").first().waitFor();
  console.log("plan after reload:", await page.locator(".ctx .todos .todo").allInnerTexts());

  step("a new thread recalls hub memory");
  await page.getByRole("button", { name: "+ New chat" }).click();
  let reply = await sendAndWait(page, "What do you remember about me?");
  console.log("assistant:", reply);
  if (!/short answers/i.test(reply)) throw new Error("deep agent did not recall the preference from hub memory");

  step("the classic runtime reads the same hub memory");
  await page.getByRole("button", { name: "Classic" }).click();
  await page.waitForFunction(() => !location.search.includes("runtime="));
  await page.getByText("Chat with assistant").waitFor();
  reply = await sendAndWait(page, "What do you remember about me?");
  console.log("assistant (classic):", reply);
  if (!/short answers/i.test(reply)) throw new Error("classic runtime did not see the deep agent's memory commit");
  await shot(page, "da-04-classic");

  await browser.close();
  if (errors.length) {
    console.log("\nconsole errors:\n" + errors.join("\n"));
    process.exit(1);
  }
  console.log("\nOK");
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
