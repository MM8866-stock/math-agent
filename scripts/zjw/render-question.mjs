// 把单题 HTML 从继承 fd 渲染成 PNG。只允许 data/blob/about，不访问外网。

import { chromium } from "playwright";
import { ftruncateSync, fsyncSync, readFileSync, writeSync } from "node:fs";
import { intArg, parseArgs } from "./args.mjs";
import { questionStylesheet } from "./question-style.mjs";

const MAX_PIXELS = 8_000_000;
const ADAPTIVE_TARGET_PIXELS = Math.floor(MAX_PIXELS * 0.98);
const DEFAULT_SCALE = 2;
const MIN_SCALE = 1;

function pixelCount(box, scale) {
  return Math.ceil(box.width * scale) * Math.ceil(box.height * scale);
}

function computeTargetScale(box) {
  if (!box || box.width <= 0 || box.height <= 0) {
    throw new Error("question render bounding box is empty");
  }
  if (pixelCount(box, MIN_SCALE) > MAX_PIXELS) {
    throw new Error("question render exceeds pixel limit");
  }
  if (pixelCount(box, DEFAULT_SCALE) <= MAX_PIXELS) {
    return DEFAULT_SCALE;
  }
  let scale = Math.floor(Math.sqrt(ADAPTIVE_TARGET_PIXELS / (box.width * box.height)) * 100) / 100;
  scale = Math.min(DEFAULT_SCALE, Math.max(MIN_SCALE, scale));
  while (scale > MIN_SCALE && pixelCount(box, scale) > MAX_PIXELS) {
    scale = Math.max(MIN_SCALE, Math.round((scale - 0.01) * 100) / 100);
  }
  if (pixelCount(box, scale) > MAX_PIXELS) {
    throw new Error("question render exceeds pixel limit");
  }
  return scale;
}

async function openQuestionPage(browser, document, scale) {
  const page = await browser.newPage({
    viewport: { width: 960, height: 400 },
    deviceScaleFactor: scale,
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
  await page.setContent(document, { waitUntil: "load" });
  return page;
}

const args = parseArgs(process.argv.slice(2));
const htmlFd = intArg(args, "html-fd", -1);
const pngFd = intArg(args, "png-fd", -1);
if (htmlFd < 0 || pngFd < 0) {
  throw new Error("inherited html-fd and png-fd are required");
}
const html = readFileSync(htmlFd, "utf8");
const browser = await chromium.launch({ headless: true });
try {
  // addStyleTag waits for a script-driven load event and hangs with JS disabled.
  // Parse our fixed stylesheet as document markup instead; keep remote JS off.
  const stylesheet = questionStylesheet;
  const document = html.includes("</head>")
    ? html.replace("</head>", `${stylesheet}</head>`)
    : `${stylesheet}${html}`;
  let scale = DEFAULT_SCALE;
  let page = await openQuestionPage(browser, document, scale);
  let locator = page.locator(".question-preview").first();
  let box = await locator.boundingBox();
  const targetScale = computeTargetScale(box);
  if (targetScale !== scale) {
    await page.close();
    scale = targetScale;
    page = await openQuestionPage(browser, document, scale);
    locator = page.locator(".question-preview").first();
    box = await locator.boundingBox();
    if (!box || box.width <= 0 || box.height <= 0 || pixelCount(box, scale) > MAX_PIXELS) {
      throw new Error("question render exceeds pixel limit");
    }
  }
  const png = await locator.screenshot({ type: "png" });
  ftruncateSync(pngFd, 0);
  let offset = 0;
  while (offset < png.length) {
    offset += writeSync(pngFd, png, offset, png.length - offset, offset);
  }
  fsyncSync(pngFd);
  process.stdout.write(JSON.stringify({
    source: "playwright_render_question_fd",
    device_scale_factor: scale,
    width: Math.ceil(box.width * scale),
    height: Math.ceil(box.height * scale)
  }));
} finally {
  await browser.close();
}
