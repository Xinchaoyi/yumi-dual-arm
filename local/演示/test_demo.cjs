"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.VLA_PLAYWRIGHT_MODULE || "playwright");

const url = process.env.VLA_TEST_URL || "http://127.0.0.1:8875";
const screenshotDirectory = process.env.VLA_TEST_SCREENSHOTS;
const realModel = process.env.VLA_TEST_REAL_MODEL === "1";
const fixturePlans = {
  normal: { target_color: "red", slot: 2, detail: "测试响应", mode: "test:vision-adapter", inference_ms: 120 },
  occlusion: { target_color: "green", slot: 2, detail: "测试响应", mode: "test:vision-adapter", inference_ms: 120 },
  timeout: { target_color: "blue", slot: 2, detail: "测试响应", mode: "test:vision-adapter", inference_ms: 120 },
};

async function waitForText(page, selector, expected) {
  await page.waitForFunction(({ selector, expected }) =>
    document.querySelector(selector).textContent === expected, { selector, expected });
}

async function checkHttp(page) {
  const health = await page.request.get(url + "/api/health");
  assert.equal(health.status(), 200);
  assert.equal((await health.json()).ok, true);

  const baseline = await page.request.post(url + "/api/baseline", {
    data: { instruction: "请把蓝色工件装进 2 号槽。", scenario: "normal" },
  });
  assert.equal(baseline.status(), 200);
  assert.deepEqual(await baseline.json(), {
    target_color: "blue", slot: 2, detail: "按指令中的颜色与槽号匹配到蓝色工件和 2 号槽。", mode: "baseline",
  });

  const ambiguous = await page.request.post(url + "/api/baseline", {
    data: { instruction: "将蓝色或绿色工件装入 2 号槽", scenario: "normal" },
  });
  assert.equal(ambiguous.status(), 400);

  const incomplete = await page.request.post(url + "/api/plan", {
    data: { instruction: "把料盘最左边的工件装入 2 号槽。", scenario: "normal" },
  });
  assert.equal(incomplete.status(), 400);
}

async function checkBrowser() {
  const browser = await chromium.launch({
    executablePath: process.env.VLA_TEST_BROWSER || undefined,
    headless: true,
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1050 } });
    const errors = [];
    const frames = new Map();
    page.on("pageerror", (error) => errors.push(error.message));
    await checkHttp(page);
    await page.goto(url + "/assembly", { waitUntil: "networkidle" });
    await page.evaluate(() => document.fonts.ready);
    await page.selectOption("#speed", "4");
    function inspectRequest(request) {
      const payload = request.postDataJSON();
      assert.deepEqual(Object.keys(payload).sort(), ["image", "instruction", "scenario"]);
      assert.equal(payload.instruction, "把料盘最左边的工件装入 2 号槽。");
      const prefix = "data:image/png;base64,";
      assert.ok(payload.image.startsWith(prefix));
      const image = Buffer.from(payload.image.slice(prefix.length), "base64");
      assert.equal(image.readUInt32BE(16), 1000);
      assert.equal(image.readUInt32BE(20), 510);
      frames.set(payload.scenario, image);
      return payload;
    }
    if (!realModel) {
      await page.route("**/api/plan", async (route) => {
        const payload = inspectRequest(route.request());
        await route.fulfill({ status: 200, json: fixturePlans[payload.scenario] });
      });
    }
    for (const [id, target, expected] of [
      ["normal", "红色工件 → 2 号槽", "已完成"],
      ["occlusion", "绿色工件 → 2 号槽", "已完成"],
      ["timeout", "蓝色工件 → 2 号槽", "已联锁停止"],
    ]) {
      await page.locator('[data-case="' + id + '"]').click();
      const responsePromise = page.waitForResponse((response) => response.url().endsWith("/api/plan"),
        { timeout: 180_000 });
      await page.locator("#start").click();
      const response = await responsePromise;
      const result = await response.json();
      assert.equal(response.status(), 200, JSON.stringify(result));
      if (realModel) {
        inspectRequest(response.request());
        console.log(JSON.stringify({ scenario: id, ...result }));
      }
      await waitForText(page, "#planTarget", target);
      await waitForText(page, "#runState", expected);
      assert.ok((await page.locator("#planMode").innerText()).includes(result.mode));
      if (id === "occlusion") {
        await page.getByRole("button", { name: /注入视觉遮挡/ }).click();
        await waitForText(page, "#fixtureState", "视觉不可确认 · 未授权");
        await waitForText(page, "#armB", "等待新帧");
        if (screenshotDirectory) {
          await page.screenshot({ path: path.join(screenshotDirectory, "demo-occlusion-wait.png"), fullPage: true });
        }
        await page.getByRole("button", { name: /装配结束/ }).click();
      }
      if (id === "timeout") {
        await waitForText(page, "#fixtureState", "工件在位 · 冻结占用");
        await waitForText(page, "#armB", "禁止进入");
        assert.equal(await page.getByRole("button", { name: /授权 B 进入/ }).count(), 0);
      }
      if (screenshotDirectory) {
        await fs.writeFile(path.join(screenshotDirectory, "camera-" + id + ".png"), frames.get(id));
        await page.screenshot({ path: path.join(screenshotDirectory, "demo-" + id + ".png"), fullPage: true });
      }
      const finish = (await page.locator("#clock").innerText()).split("/")[1].trim();
      console.log(id + ": " + expected + " · " + finish + " · " + await page.locator("#eventCount").innerText());
    }
    assert.ok(!frames.get("normal").equals(frames.get("occlusion")));
    assert.ok(!frames.get("normal").equals(frames.get("timeout")));

    await page.locator("#reset").click();
    await page.selectOption("#backend", "baseline");
    await page.getByRole("button", { name: "按颜色" }).click();
    await page.locator('[data-case="normal"]').click();
    await page.locator("#start").click();
    await waitForText(page, "#runState", "已完成");
    await waitForText(page, "#planMode", "规则基线");
    await waitForText(page, "#planTarget", "蓝色工件 → 2 号槽");
    await page.locator("#playPause").click();
    await waitForText(page, "#runState", "执行中");
    await page.locator("#playPause").click();
    await page.locator("#reset").click();
    await waitForText(page, "#runState", "待运行");
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
    if (screenshotDirectory) {
      await page.screenshot({ path: path.join(screenshotDirectory, "demo-mobile.png"), fullPage: true });
    }
    assert.deepEqual(errors, []);
    console.log("baseline, replay, reset, mobile width: pass");
  } finally {
    await browser.close();
  }
}

(async () => {
  if (screenshotDirectory) await fs.mkdir(screenshotDirectory, { recursive: true });
  await checkBrowser();
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
