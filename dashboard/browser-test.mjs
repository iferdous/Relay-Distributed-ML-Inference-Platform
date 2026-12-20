// Start an isolated loopback console and exercise the production bundle.
import assert from "node:assert/strict";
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
