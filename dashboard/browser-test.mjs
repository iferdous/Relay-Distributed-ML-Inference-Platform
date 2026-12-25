// Start an isolated loopback console and exercise the production bundle.
import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright-core";

const base = "http://127.0.0.1:18173";
const server = spawn(
  process.env.PYTHON || "python3",
  ["server.py", "--port", "18173"],
  {
    cwd: new URL(".", import.meta.url),
    stdio: "ignore",
  },
);
const stopped = once(server, "exit");
let browser;
try {
  let started = false;
  for (let i = 0; i < 60; i++) {
    if (server.exitCode !== null) throw Error("Console could not start");
    try {
      started = (await fetch(base + "/api/trials")).ok;
    } catch {}
    if (started) break;
    await delay(100);
  }
  assert.ok(started, "Console did not become ready");
  browser = await chromium.launch({
    channel: "chrome",
    executablePath: process.env.CHROME_BIN,
  });
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  await page.goto(base);
  await page.getByRole("heading", { name: "Trial measurements" }).waitFor();
  const finalResponse = await fetch(base + "/api/final-study");
  const report = await finalResponse.json();
  if (report) {
    await page.selectOption("#group", "Final study");
    await page.getByRole("heading", { name: "All paired outcomes" }).waitFor();
    await page
      .getByRole("heading", { name: "Observed reachability and recovery" })
      .waitFor();
    const rows = await page
      .locator("section")
      .filter({
        has: page.getByRole("heading", { name: "All paired outcomes" }),
      })
      .locator("tbody tr")
      .count();
    assert.equal(rows, report.pairs.length * 2);
    if (process.env.RELAY_SHOWCASE_SCREENSHOTS) {
      const directory = resolve(process.env.RELAY_SHOWCASE_SCREENSHOTS);
      await mkdir(directory, { recursive: true });
      await page.setViewportSize({ width: 1440, height: 920 });
      await page.screenshot({ path: resolve(directory, "final-goodput.png") });
      await page
        .getByRole("heading", { name: "Observed reachability and recovery" })
        .scrollIntoViewIfNeeded();
      await page.screenshot({ path: resolve(directory, "final-recovery.png") });
    }
  }
  await page.selectOption("#group", "Autoscaling");
  await page.getByRole("heading", { name: "Phase measurements" }).waitFor();
  await page.getByRole("cell", { name: "451.4", exact: true }).waitFor();
  await page.selectOption("#group", "Routing");
  await page.selectOption("#condition", "slow-b");
  await page.selectOption("#rate", "36");
  assert.equal(await page.locator("tbody tr").count(), 4);
  await page.getByRole("link", { name: "System visualizer" }).click();
  await page.getByRole("button", { name: "Next step" }).click();
  await page.getByText("FIFO  ·  A → B → C → D").waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("link", { name: "Benchmark lab" }).click();
  await page.getByRole("heading", { name: "Trial measurements" }).waitFor();
  assert.ok(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  assert.deepEqual(errors, []);
  console.log(
    "Verified comparison, scaling, pipeline stepping and mobile layout.",
  );
} finally {
  await browser?.close();
  if (server.exitCode === null) server.kill();
  await stopped;
}
