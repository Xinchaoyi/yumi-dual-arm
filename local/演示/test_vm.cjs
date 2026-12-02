"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.VLA_PLAYWRIGHT_MODULE || "playwright");
const url = process.env.VLA_TEST_URL || "http://127.0.0.1:8875";
const folder = process.env.VLA_TEST_SCREENSHOTS;

async function screenshot(page, name) {
  if (!folder) return;
  await fs.mkdir(folder, { recursive: true });
  await page.screenshot({ path: path.join(folder, name), fullPage: true });
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.VLA_TEST_BROWSER || undefined });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const reply = await page.request.get(url + "/api/vm-results");
    const data = await reply.json();
    assert.equal(reply.status(), 200, JSON.stringify(data));
    assert.equal(data.summary.arm_joints, 14);
    assert.equal(Object.values(data.trace).flat().length, data.summary.samples);
    console.log(JSON.stringify({ source: data.source, trace: data.trace_source,
      samples: data.summary.samples, joints: data.summary.arm_joints,
      median: data.summary.round_trip_median_ms, max: data.summary.round_trip_max_ms }));

    await page.goto(url, { waitUntil: "networkidle" });
    await page.waitForFunction((expected) => document.querySelector("#samples").textContent === String(expected),
      data.summary.samples);
    assert.equal(await page.title(), "YuMi 双臂控制与调试");
    assert.equal(await page.locator("#legend span").count(), 3);
    await page.locator("#play").click();
    await page.waitForFunction(() => Number(document.querySelector("#cursor").value) > 5);
    await page.locator("#play").click();
    assert.notEqual(await page.locator("#time").innerText(), "0.00 s");
    await screenshot(page, "yumi-records.png");

    const diagnose = page.waitForResponse((response) => response.url().endsWith("/api/vm-diagnose"));
    await page.locator("#ask").click();
    const diagnostic = await diagnose;
    const result = await diagnostic.json();
    assert.equal(diagnostic.status(), 200, JSON.stringify(result));
    assert.equal(result.method, "async");
    assert.equal(result.focus, "position");
    await page.waitForSelector('[data-focus="position"][aria-pressed="true"]');
    assert.equal(await page.locator('[data-method="async"]').getAttribute("aria-pressed"), "true");
    assert.match(await page.locator("#answer").innerText(), /llama\.cpp/);
    console.log(JSON.stringify(result));
    await screenshot(page, "yumi-diagnose.png");

    await page.locator('[data-focus="timing"]').click();
    if (data.source === "archived") {
      assert.match(await page.locator("#chartNotice").innerText(), /未记录逐样本 RTT/);
      assert.equal(await page.locator("#cursor").isDisabled(), true);
      assert.ok(Object.values(data.trace).flat().every((row) => row.round_trip_ms === undefined));
    }
    await page.locator('[data-focus="joints"]').click();
    assert.match(await page.locator("#readout").innerText(), /关节 1–7/);
    await page.locator("#reload").click();
    await page.waitForFunction(() => !document.querySelector("#reload").disabled);
    const samePageReplay = page.getByRole("link", { name: "三维模型回放" });
    await samePageReplay.click();
    await page.waitForURL("**/#replay");
    assert.equal(await samePageReplay.getAttribute("aria-current"), "location");
    const viewer = page.frameLocator("#replay iframe");
    await viewer.locator("#viewport canvas").waitFor();
    await viewer.locator("#method").selectOption("pad");
    assert.equal(await viewer.locator("#delay").innerText(), "6 / 6 步");
    await viewer.locator("#run").click();
    await viewer.locator("#time").filter({ hasNotText: /^0\.00\s*\// }).waitFor();
    assert.equal(page.context().pages().length, 1);

    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("link", { name: "调试记录" }).click();
    await page.waitForURL("**/#records");
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    await screenshot(page, "yumi-mobile.png");
    await page.getByRole("link", { name: "二维协作示例" }).click();
    await page.waitForURL("**/#assembly");
    const assembly = page.frameLocator("#assembly iframe");
    await assembly.locator("#workcell").waitFor();
    await assembly.locator("#backend").selectOption("baseline");
    const planResponse = page.waitForResponse((response) => response.url().endsWith("/api/baseline"));
    await assembly.locator("#start").click();
    assert.equal((await planResponse).status(), 200);
    await assembly.locator("#planTarget").filter({ hasText: "2 号槽" }).waitFor();
    assert.equal(page.context().pages().length, 1);
    assert.deepEqual(errors, []);
    console.log("YuMi records, true model routing, embedded 3D replay, 2D planning, and mobile layout: pass");
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
