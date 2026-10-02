// 把单题 HTML 从继承 fd 渲染成 PNG。只允许 data/blob/about，不访问外网。

import { chromium } from "playwright";
import { ftruncateSync, fsyncSync, readFileSync, writeSync } from "node:fs";
import { intArg, parseArgs } from "./args.mjs";

const args = parseArgs(process.argv.slice(2));
const htmlFd = intArg(args, "html-fd", -1);
const pngFd = intArg(args, "png-fd", -1);
if (htmlFd < 0 || pngFd < 0) {
  throw new Error("inherited html-fd and png-fd are required");
}
const html = readFileSync(htmlFd, "utf8");
const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage({
    viewport: { width: 960, height: 400 },
    deviceScaleFactor: 2,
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
  // addStyleTag waits for a script-driven load event and hangs with JS disabled.
  // Parse our fixed stylesheet as document markup instead; keep remote JS off.
  const stylesheet = `<style>
    body { margin: 0; background: white; color: black; }
    .question-preview { width: 884px; padding: 16px; font: 18px/1.7 Arial, sans-serif; overflow-wrap: anywhere; }
    img { max-width: 100%; vertical-align: middle; }
    table { border-collapse: collapse; }
    td, th { border: 1px solid #888; padding: 4px; }
    .op-item { display: inline-block; margin-right: 24px; }
  </style>`;
  const document = html.includes("</head>")
    ? html.replace("</head>", `${stylesheet}</head>`)
    : `${stylesheet}${html}`;
  await page.setContent(document, { waitUntil: "load" });
  const locator = page.locator(".question-preview").first();
  const box = await locator.boundingBox();
  if (!box || box.width * box.height * 4 > 8000000) throw new Error("question render exceeds pixel limit");
  const png = await locator.screenshot({ type: "png" });
  ftruncateSync(pngFd, 0);
  let offset = 0;
  while (offset < png.length) {
    offset += writeSync(pngFd, png, offset, png.length - offset, offset);
  }
  fsyncSync(pngFd);
  process.stdout.write(JSON.stringify({ source: "playwright_render_question_fd" }));
} finally {
  await browser.close();
}
