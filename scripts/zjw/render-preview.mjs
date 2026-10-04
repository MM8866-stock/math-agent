// 模块职责：项目开发、运行与验收脚本（scripts/zjw/render-preview.mjs）。

import { chromium } from "playwright";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs, requireArg } from "./args.mjs";

const args = parseArgs(process.argv.slice(2));
const inputPath = resolve(requireArg(args, "input"));
const outputPath = resolve(requireArg(args, "output"));
const reportPath = args.report ? resolve(String(args.report)) : null;

await mkdir(dirname(outputPath), { recursive: true });
if (reportPath) {
  await mkdir(dirname(reportPath), { recursive: true });
}

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({
    viewport: { width: 900, height: 1200 },
    deviceScaleFactor: 2
  });
  await page.goto(pathToFileURL(inputPath).href, { waitUntil: "networkidle" });
  const locator = page.locator(".question-preview").first();
  await locator.screenshot({ path: outputPath });
  if (reportPath) {
    await writeFile(
      reportPath,
      JSON.stringify(
        {
          source: "playwright_render_preview",
          input: inputPath,
          output: outputPath
        },
        null,
        2
      ),
      "utf8"
    );
  }
} finally {
  await browser.close();
}
