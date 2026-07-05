import { chromium } from "playwright";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { intArg, parseArgs, requireArg } from "./args.mjs";

const args = parseArgs(process.argv.slice(2));
const inputPath = resolve(requireArg(args, "input"));
const outputPath = resolve(requireArg(args, "output"));
const reportPath = args.report ? resolve(String(args.report)) : null;
const viewportWidth = intArg(args, "viewport-width", 960);
const viewportHeight = intArg(args, "viewport-height", 1400);
const deviceScaleFactor = intArg(args, "device-scale-factor", 2);

await mkdir(dirname(outputPath), { recursive: true });
if (reportPath) {
  await mkdir(dirname(reportPath), { recursive: true });
}

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({
    viewport: { width: viewportWidth, height: viewportHeight },
    deviceScaleFactor
  });
  await page.goto(pathToFileURL(inputPath).href, { waitUntil: "networkidle" });
  await page.pdf({
    path: outputPath,
    format: "A4",
    printBackground: true,
    margin: { top: "16mm", right: "14mm", bottom: "16mm", left: "14mm" }
  });
  if (reportPath) {
    await writeFile(
      reportPath,
      JSON.stringify(
        {
          source: "playwright_render_paper",
          input: inputPath,
          output: outputPath,
          page_count: null,
          viewport: {
            width: viewportWidth,
            height: viewportHeight,
            device_scale_factor: deviceScaleFactor
          }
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
