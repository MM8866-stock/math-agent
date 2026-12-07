// 把单题 HTML 从继承 fd 渲染成 PNG。只允许 data/blob/about，不访问外网。

import { chromium } from "playwright";
import { ftruncateSync, fsyncSync, readFileSync, writeSync } from "node:fs";
import { createInterface } from "node:readline";
import { intArg, parseArgs } from "./args.mjs";
import { questionStylesheet } from "./question-style.mjs";

const MAX_PIXELS = 8_000_000;
const ADAPTIVE_TARGET_PIXELS = Math.floor(MAX_PIXELS * 0.98);
const DEFAULT_SCALE = 2;
const MIN_SCALE = 1;
const MAX_BATCH_HTML_BYTES = 64 * 1024 * 1024;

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

async function renderOneQuestion(browser, html) {
  // addStyleTag waits for a script-driven load event and hangs with JS disabled.
  // Parse our fixed stylesheet as document markup instead; keep remote JS off.
  const stylesheet = questionStylesheet;
  const document = html.includes("</head>")
    ? html.replace("</head>", `${stylesheet}</head>`)
    : `${stylesheet}${html}`;
  let scale = DEFAULT_SCALE;
  let page = await openQuestionPage(browser, document, scale);
  try {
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
    return {
      png,
      scale,
      width: Math.ceil(box.width * scale),
      height: Math.ceil(box.height * scale)
    };
  } finally {
    await page.close();
  }
}

async function browserProcessId(browser) {
  // Playwright 的 Browser 不暴露子进程句柄，通过 CDP 读取浏览器主进程 PID。
  try {
    const session = await browser.newBrowserCDPSession();
    try {
      const { processInfo } = await session.send("SystemInfo.getProcessInfo");
      const browserInfo = processInfo.find((item) => item.type === "browser");
      return browserInfo?.id ?? null;
    } finally {
      await session.detach();
    }
  } catch {
    return null;
  }
}

async function runBatchStdio() {
  const browser = await chromium.launch({ headless: true });
  const browserPid = await browserProcessId(browser);
  const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
  let closing = false;
  const shutdown = async () => {
    if (closing) {
      return;
    }
    closing = true;
    try {
      rl.close();
    } catch {
      // stdin may already be closed by the parent.
    }
    try {
      await browser.close();
    } catch {
      // Browser may already have exited.
    }
  };
  const onSignal = () => {
    void shutdown().finally(() => process.exit(0));
  };
  process.once("SIGTERM", onSignal);
  process.once("SIGINT", onSignal);
  try {
    for await (const line of rl) {
      if (!line.trim()) {
        continue;
      }
      let reqId = null;
      try {
        const req = JSON.parse(line);
        reqId = req?.id ?? null;
        if (typeof req?.html_b64 !== "string") {
          throw new Error("html_b64 is required");
        }
        const htmlBuf = Buffer.from(req.html_b64, "base64");
        if (!htmlBuf.length || htmlBuf.length > MAX_BATCH_HTML_BYTES) {
          throw new Error("question html is empty or exceeds size limit");
        }
        const rendered = await renderOneQuestion(browser, htmlBuf.toString("utf8"));
        process.stdout.write(JSON.stringify({
          id: reqId,
          ok: true,
          browser_pid: browserPid,
          source: "playwright_render_question_batch",
          device_scale_factor: rendered.scale,
          width: rendered.width,
          height: rendered.height,
          png_b64: rendered.png.toString("base64")
        }) + "\n");
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        process.stdout.write(JSON.stringify({
          id: reqId,
          ok: false,
          browser_pid: browserPid,
          error: message
        }) + "\n");
      }
    }
  } finally {
    process.removeListener("SIGTERM", onSignal);
    process.removeListener("SIGINT", onSignal);
    await shutdown();
  }
}

const rawArgs = process.argv.slice(2);
if (rawArgs.includes("--batch-stdio")) {
  await runBatchStdio();
} else {
  const args = parseArgs(rawArgs);
  const htmlFd = intArg(args, "html-fd", -1);
  const pngFd = intArg(args, "png-fd", -1);
  if (htmlFd < 0 || pngFd < 0) {
    throw new Error("inherited html-fd and png-fd are required");
  }
  const html = readFileSync(htmlFd, "utf8");
  const browser = await chromium.launch({ headless: true });
  try {
    const rendered = await renderOneQuestion(browser, html);
    ftruncateSync(pngFd, 0);
    let offset = 0;
    while (offset < rendered.png.length) {
      offset += writeSync(pngFd, rendered.png, offset, rendered.png.length - offset, offset);
    }
    fsyncSync(pngFd);
    process.stdout.write(JSON.stringify({
      source: "playwright_render_question_fd",
      device_scale_factor: rendered.scale,
      width: rendered.width,
      height: rendered.height
    }));
  } finally {
    await browser.close();
  }
}
