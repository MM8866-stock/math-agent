// 模块职责：项目开发、运行与验收脚本（scripts/zjw/render-paper.mjs）。

import { chromium } from "playwright";
import { ftruncateSync, fsyncSync, readFileSync, writeSync } from "node:fs";
import { intArg, parseArgs } from "./args.mjs";

const args = parseArgs(process.argv.slice(2));
const htmlFd = intArg(args, "html-fd", -1);
const pdfFd = intArg(args, "pdf-fd", -1);
if (htmlFd < 0 || pdfFd < 0) {
  throw new Error("inherited html-fd and pdf-fd are required");
}
const viewportWidth = intArg(args, "viewport-width", 960);
const viewportHeight = intArg(args, "viewport-height", 1400);
const deviceScaleFactor = intArg(args, "device-scale-factor", 2);
const html = readFileSync(htmlFd, "utf8");

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({
    viewport: { width: viewportWidth, height: viewportHeight },
    deviceScaleFactor,
    javaScriptEnabled: false
  });
  await page.route("**/*", async (route) => {
    const protocol = new URL(route.request().url()).protocol;
    if (["data:", "blob:", "about:"].includes(protocol)) {
      await route.continue();
      return;
    }
    await route.abort("blockedbyclient");
  });
  await page.setContent(html, { waitUntil: "load" });
  await page.waitForFunction(() =>
    Array.from(document.images).every((image) => image.complete)
  );
  const imageStatus = await page.evaluate(() => {
    const images = Array.from(document.images);
    return {
      total: images.length,
      broken: images.filter((image) => image.naturalWidth <= 0).length
    };
  });
  if (imageStatus.broken > 0) {
    throw new Error(
      `render image validation failed: ${imageStatus.broken} of ${imageStatus.total} images did not decode`
    );
  }
  const pdf = await page.pdf({
    format: "A4",
    printBackground: true,
    margin: { top: "16mm", right: "14mm", bottom: "16mm", left: "14mm" }
  });
  ftruncateSync(pdfFd, 0);
  let offset = 0;
  while (offset < pdf.length) {
    offset += writeSync(pdfFd, pdf, offset, pdf.length - offset, offset);
  }
  fsyncSync(pdfFd);
  process.stdout.write(JSON.stringify({
    source: "playwright_render_paper_fd",
    page_count: null,
    viewport: {
      width: viewportWidth,
      height: viewportHeight,
      device_scale_factor: deviceScaleFactor
    }
  }));
} finally {
  await browser.close();
}
