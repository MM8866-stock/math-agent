// 模块职责：项目开发、运行与验收脚本（scripts/zjw/resolve-challenge.mjs）。

import { chromium } from "playwright";
import { closeSync, readFileSync, writeSync } from "node:fs";

const MAX_OUTPUT_BYTES = 4096;
const FAILURE_RESULT = Object.freeze({ ok: false });
const TIMEOUT_RESULT = Object.freeze({ ok: false, timedOut: true });
const inputFd = fdArgument("input-fd");
const outputFd = fdArgument("output-fd");

let result = FAILURE_RESULT;
try {
  if (inputFd < 0 || outputFd < 0) {
    throw new Error("invalid inherited descriptor");
  }
  const rawInput = readFileSync(inputFd, "utf8");
  closeQuietly(inputFd);
  result = await resolveChallenge(parseInput(rawInput));
} catch (error) {
  result = error?.name === "TimeoutError" ? TIMEOUT_RESULT : FAILURE_RESULT;
}
writeResult(outputFd, result);
closeQuietly(outputFd);

async function resolveChallenge({ url, html, userAgent }) {
  let browser;
  let context;
  try {
    browser = await chromium.launch({
      headless: true,
      chromiumSandbox: true,
      timeout: 5000,
      args: [
        "--host-resolver-rules=MAP * ~NOTFOUND",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
      ]
    });
    context = await browser.newContext({
      offline: true,
      serviceWorkers: "block",
      acceptDownloads: false,
      userAgent
    });
    await context.routeWebSocket("**/*", (webSocketRoute) => webSocketRoute.close());

    const page = await context.newPage();
    let initialNavigationServed = false;
    let signalReload;
    let reloadSettled = false;
    const reloadSignal = new Promise((resolve) => {
      signalReload = (value) => {
        if (!reloadSettled) {
          reloadSettled = true;
          resolve(value);
        }
      };
    });

    await context.route("**/*", async (route) => {
      try {
        const request = route.request();
        const isMainFrameNavigation =
          request.isNavigationRequest() && request.frame() === page.mainFrame();
        const isExactGet = request.method() === "GET" && request.url() === url;
        if (!initialNavigationServed && isMainFrameNavigation && isExactGet) {
          initialNavigationServed = true;
          await route.fulfill({
            status: 200,
            headers: {
              "Cache-Control": "no-store",
              "Content-Security-Policy":
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; " +
                "img-src data:; connect-src 'none'; frame-src 'none'; child-src 'none'; " +
                "worker-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
              "Content-Type": "text/html; charset=utf-8",
              "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
              "Referrer-Policy": "no-referrer",
              "X-Content-Type-Options": "nosniff",
              "X-DNS-Prefetch-Control": "off"
            },
            body: html
          });
          return;
        }
        if (isMainFrameNavigation) {
          signalReload(initialNavigationServed && isExactGet);
        }
        await route.abort("blockedbyclient");
      } catch {
        signalReload(false);
        await route.abort("blockedbyclient").catch(() => undefined);
      }
    });
    page.on("download", (download) => {
      void download.cancel().catch(() => undefined);
    });
    page.on("popup", (popup) => {
      void popup.close().catch(() => undefined);
    });

    try {
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 4000 });
    } catch (error) {
      // 成功触发重载也可能中断初次导航，最终以拦截到的同页重载信号为准。
      if (!reloadSettled && error?.name === "TimeoutError") return TIMEOUT_RESULT;
    }
    const didReload = await withTimeout(reloadSignal, 4000, null);
    if (didReload === null) return TIMEOUT_RESULT;
    if (!didReload) {
      return FAILURE_RESULT;
    }
    const cookies = await context.cookies(url);
    return {
      ok: true,
      cookies: cookies.map(({ name, value, domain, path, expires }) => ({ name, value, domain, path, expires }))
    };
  } finally {
    if (context) {
      await context.close().catch(() => undefined);
    }
    if (browser) {
      await browser.close().catch(() => undefined);
    }
  }
}

function parseInput(rawInput) {
  const input = JSON.parse(rawInput);
  if (!input || typeof input !== "object") {
    throw new Error("invalid input");
  }
  const { url, html, userAgent } = input;
  if (typeof url !== "string" || typeof html !== "string" || typeof userAgent !== "string") {
    throw new Error("invalid input fields");
  }
  const parsed = new URL(url);
  if (
    parsed.protocol !== "https:" ||
    parsed.hostname !== "zujuan.xkw.com" ||
    (parsed.port !== "" && parsed.port !== "443") ||
    parsed.username !== "" ||
    parsed.password !== ""
  ) {
    throw new Error("invalid challenge URL");
  }
  if (userAgent.length === 0 || userAgent.length > 1024 || /[\u0000-\u001f\u007f]/u.test(userAgent)) {
    throw new Error("invalid user agent");
  }
  return { url, html, userAgent };
}

async function withTimeout(promise, milliseconds, fallback) {
  let timer;
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => resolve(fallback), milliseconds);
  });
  try {
    return await Promise.race([promise, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

function fdArgument(name) {
  const flag = `--${name}`;
  const index = process.argv.indexOf(flag);
  if (index < 0 || index + 1 >= process.argv.length) {
    return -1;
  }
  const value = Number(process.argv[index + 1]);
  return Number.isSafeInteger(value) && value >= 0 ? value : -1;
}

function writeResult(fileDescriptor, value) {
  if (fileDescriptor < 0) {
    return;
  }
  try {
    let encoded = Buffer.from(JSON.stringify(value), "utf8");
    if (encoded.length > MAX_OUTPUT_BYTES) {
      encoded = Buffer.from(JSON.stringify(FAILURE_RESULT), "utf8");
    }
    let offset = 0;
    while (offset < encoded.length) {
      const written = writeSync(
        fileDescriptor,
        encoded,
        offset,
        encoded.length - offset,
        null
      );
      if (written <= 0) {
        return;
      }
      offset += written;
    }
  } catch {
    // The parent treats an empty pipe exactly like the fixed failure result.
  }
}

function closeQuietly(fileDescriptor) {
  if (fileDescriptor < 0) {
    return;
  }
  try {
    closeSync(fileDescriptor);
  } catch {
    // Descriptor cleanup must not expose runtime details.
  }
}
