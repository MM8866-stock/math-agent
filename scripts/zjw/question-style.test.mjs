// 用 Playwright 在真实浏览器里校验题目样式表的渲染约束。
import assert from "node:assert/strict";
import { test } from "node:test";
import { join } from "node:path";
import { chromium } from "playwright";
import { questionStylesheet } from "./question-style.mjs";

// Structural fixture only: no private question text or network assets.
const fragment = `<div class="question-preview">
  <p>Data table in the question (must retain borders):</p>
  <table id="data"><tr><th>x</th><th>y</th></tr><tr><td>1</td><td>2</td></tr></table>
  <p>Options laid out in cells (no boxes):</p>
  <table class="ques-option" style="border: 1px solid black"><tr>
    <td id="option-a" style="border: 1px solid black">A. 0</td><td>B. 1</td><td>C. 2</td><td>D. 3</td>
  </tr></table>
  <table><tr><td class="op-item" id="op-cell">A. 10</td><td class="op-item">B. 20</td></tr></table>
  <p>Table within an option (only the outer layout loses borders):</p>
  <table class="ques-option"><tr><td>A. <table id="nested"><tr><td>3</td><td>4</td></tr></table></td><td>B. none</td></tr></table>
  <div class="op-item" id="inline">A. inline option</div><div class="op-item">B. inline option</div>
</div>`;

test("Chromium: only option-layout borders disappear; data tables and inline layout survive", async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 960, height: 700 }, javaScriptEnabled: false });
    await page.route("**/*", route => route.abort());
    await page.setContent(`<!doctype html><html><head>${questionStylesheet}</head><body>${fragment}</body></html>`);
    const css = selector => page.locator(selector).evaluateAll(nodes => nodes.map(node => ({
      border: getComputedStyle(node).borderTopWidth,
      display: getComputedStyle(node).display,
    })));
    assert.deepEqual(await css("#option-a"), [{ border: "0px", display: "table-cell" }]);
    assert.deepEqual(await css("#op-cell"), [{ border: "0px", display: "table-cell" }]);
    for (const item of await css("#data td, #data th, #nested td")) assert.equal(item.border, "1px");
    assert.equal((await css("#inline"))[0].display, "inline-block");
    assert.equal(await page.locator("table").count(), 5);
    const shot = await page.locator(".question-preview").screenshot({
      ...(process.env.PI_SCRATCH_DIR ? { path: join(process.env.PI_SCRATCH_DIR, "question-options-chromium.png") } : {}),
    });
    assert.equal(shot.subarray(1, 4).toString(), "PNG");
  } finally {
    await browser.close();
  }
});
