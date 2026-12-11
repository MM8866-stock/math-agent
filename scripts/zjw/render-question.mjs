// 把单题 HTML 从继承 fd 渲染成 PNG。只允许 data/blob/about，不访问外网。

import { chromium } from "playwright";
import { ftruncateSync, fsyncSync, readFileSync, writeFileSync, writeSync } from "node:fs";
import { join } from "node:path";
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

async function openQuestionContext(browser, scale) {
  const context = await browser.newContext({
    viewport: { width: 960, height: 400 },
    deviceScaleFactor: scale,
    javaScriptEnabled: false
  });
  await context.route("**/*", async (route) => {
    const protocol = new URL(route.request().url()).protocol;
    if (["data:", "blob:", "about:"].includes(protocol)) {
      await route.continue();
      return;
    }
    await route.abort("blockedbyclient");
  });
  return context;
}

async function renderOneQuestion(browser, defaultContext, html, reusablePage = null) {
  // addStyleTag waits for a script-driven load event and hangs with JS disabled.
  // Parse our fixed stylesheet as document markup instead; keep remote JS off.
  const stylesheet = questionStylesheet;
  const document = html.includes("</head>")
    ? html.replace("</head>", `${stylesheet}</head>`)
    : `${stylesheet}${html}`;
  const page = reusablePage ?? await defaultContext.newPage();
  try {
    await page.setContent(document, { waitUntil: "load" });
    const locator = page.locator(".question-preview").first();
    const box = await locator.boundingBox();
    const targetScale = computeTargetScale(box);
    if (targetScale !== DEFAULT_SCALE) {
      const adaptiveContext = await openQuestionContext(browser, targetScale);
      try {
        const adaptivePage = await adaptiveContext.newPage();
        await adaptivePage.setContent(document, { waitUntil: "load" });
        const adaptiveLocator = adaptivePage.locator(".question-preview").first();
        const adaptiveBox = await adaptiveLocator.boundingBox();
        if (!adaptiveBox || adaptiveBox.width <= 0 || adaptiveBox.height <= 0 || pixelCount(adaptiveBox, targetScale) > MAX_PIXELS) {
          throw new Error("question render exceeds pixel limit");
        }
        const png = await adaptiveLocator.screenshot({ type: "png" });
        return {
          png,
          scale: targetScale,
          width: Math.ceil(adaptiveBox.width * targetScale),
          height: Math.ceil(adaptiveBox.height * targetScale)
        };
      } finally {
        await adaptiveContext.close();
      }
    }
    const png = await locator.screenshot({ type: "png" });
    return {
      png,
      scale: DEFAULT_SCALE,
      width: Math.ceil(box.width * DEFAULT_SCALE),
      height: Math.ceil(box.height * DEFAULT_SCALE)
    };
  } finally {
    if (reusablePage === null) {
      await page.close();
    }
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

function requestHtml(item) {
  let htmlBuf;
  if (typeof item?.html === "string") {
    htmlBuf = Buffer.from(item.html, "utf8");
  } else if (typeof item?.html_b64 === "string") {
    htmlBuf = Buffer.from(item.html_b64, "base64");
  } else {
    throw new Error("html or html_b64 is required");
  }
  if (!htmlBuf.length || htmlBuf.length > MAX_BATCH_HTML_BYTES) {
    throw new Error("question html is empty or exceeds size limit");
  }
  return htmlBuf.toString("utf8");
}

function batchConcurrency(raw) {
  if (!Number.isInteger(raw)) {
    return 4;
  }
  return Math.max(1, Math.min(raw, 8));
}

async function renderBatchRequest(browser, defaultContext, req) {
  if (!Array.isArray(req.batch) || req.batch.length === 0) {
    throw new Error("batch is required");
  }
  const results = new Array(req.batch.length);
  const laneCount = Math.min(batchConcurrency(req.concurrency), req.batch.length);
  let nextIndex = 0;
  const lanes = Array.from({ length: laneCount }, async () => {
    const page = await defaultContext.newPage();
    try {
      while (true) {
        const index = nextIndex;
        nextIndex += 1;
        if (index >= req.batch.length) {
          return;
        }
        const item = req.batch[index];
        const key = item?.key ?? null;
        try {
          if (typeof key !== "string" || !key) {
            throw new Error("batch key is required");
          }
          const rendered = await renderOneQuestion(browser, defaultContext, requestHtml(item), page);
          const result = {
            key,
            ok: true,
            device_scale_factor: rendered.scale,
            width: rendered.width,
            height: rendered.height
          };
          if (typeof req.output_dir === "string" && req.output_dir) {
            const pngFile = join(req.output_dir, `${index}.png`);
            writeFileSync(pngFile, rendered.png, { flag: "w", mode: 0o600 });
            result.png_file = pngFile;
          } else {
            result.png_b64 = rendered.png.toString("base64");
          }
          results[index] = result;
        } catch (err) {
          results[index] = {
            key,
            ok: false,
            error: err instanceof Error ? err.message : String(err)
          };
        }
      }
    } finally {
      await page.close();
    }
  });
  await Promise.all(lanes);
  return results;
}

async function runBatchStdio() {
  const browser = await chromium.launch({ headless: true });
  const defaultContext = await openQuestionContext(browser, DEFAULT_SCALE);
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
        if (Array.isArray(req?.batch)) {
          const results = await renderBatchRequest(browser, defaultContext, req);
          process.stdout.write(JSON.stringify({
            id: reqId,
            ok: true,
            browser_pid: browserPid,
            results
          }) + "\n");
          continue;
        }
        const rendered = await renderOneQuestion(browser, defaultContext, requestHtml(req));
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
    try {
      await defaultContext.close();
    } finally {
      await shutdown();
    }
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
  const defaultContext = await openQuestionContext(browser, DEFAULT_SCALE);
  try {
    const rendered = await renderOneQuestion(browser, defaultContext, html);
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
    try {
      await defaultContext.close();
    } finally {
      await browser.close();
    }
  }
}
