import { resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { setTimeout as delay } from "node:timers/promises";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import {
  ensurePrivateDir,
  LoginCookieError,
  PAGE_HOST,
  readBackendEnv,
  resolveCookiePath,
  resolveProfileDir,
  ROOT_DIR,
  selectCookies,
  writeCookieFile,
} from "./session-files.mjs";
import {
  BROWSER_VIEWPORT,
  buildPersistentContextOptions,
  hasLiveUserToken,
  isZjwAuthenticatedPageUrl,
  LOGIN_URL,
  probePageSession,
} from "./session-probe.mjs";

export { resolveCookiePath, selectCookies, writeCookieFile };

const DEFAULT_INTERACTIVE_TIMEOUT_MS = 300_000;
const MIN_INTERACTIVE_TIMEOUT_MS = 1_000;
const MAX_INTERACTIVE_TIMEOUT_MS = 600_000;
const DEFAULT_POLL_INTERVAL_MS = 800;

export const STREAM_VIEWPORT = BROWSER_VIEWPORT;
const ALLOWED_STREAM_BUTTONS = new Set(["left", "middle", "right"]);
const ALLOWED_STREAM_KEYS = new Set([
  "Enter",
  "Backspace",
  "Delete",
  "Tab",
  "Escape",
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "Home",
  "End",
  "PageUp",
  "PageDown",
  " ",
]);
const MAX_STREAM_TEXT_LEN = 256;
const MAX_STREAM_LINE_BYTES = 8192;
const STREAM_CONTROL_CHARS = /[\x00-\x1f\x7f]/;

function clampCoordinate(value, max) {
  if (typeof value !== "number" || !Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(max, Math.round(value)));
}

export async function dispatchStreamInput(page, command) {
  if (!page || !command || typeof command !== "object") return false;
  switch (command.type) {
    case "mouse_move": {
      const x = clampCoordinate(command.x, STREAM_VIEWPORT.width);
      const y = clampCoordinate(command.y, STREAM_VIEWPORT.height);
      await page.mouse.move(x, y);
      return true;
    }
    case "mouse_down": {
      const x = clampCoordinate(command.x, STREAM_VIEWPORT.width);
      const y = clampCoordinate(command.y, STREAM_VIEWPORT.height);
      const button = ALLOWED_STREAM_BUTTONS.has(command.button) ? command.button : "left";
      await page.mouse.move(x, y);
      await page.mouse.down({ button });
      return true;
    }
    case "mouse_up": {
      const x = clampCoordinate(command.x, STREAM_VIEWPORT.width);
      const y = clampCoordinate(command.y, STREAM_VIEWPORT.height);
      const button = ALLOWED_STREAM_BUTTONS.has(command.button) ? command.button : "left";
      await page.mouse.move(x, y);
      await page.mouse.up({ button });
      return true;
    }
    case "wheel": {
      const dx =
        typeof command.delta_x === "number" && Number.isFinite(command.delta_x)
          ? Math.max(-2000, Math.min(2000, command.delta_x))
          : 0;
      const dy =
        typeof command.delta_y === "number" && Number.isFinite(command.delta_y)
          ? Math.max(-2000, Math.min(2000, command.delta_y))
          : 0;
      if (typeof command.x === "number" && typeof command.y === "number") {
        await page.mouse.move(
          clampCoordinate(command.x, STREAM_VIEWPORT.width),
          clampCoordinate(command.y, STREAM_VIEWPORT.height),
        );
      }
      await page.mouse.wheel(dx, dy);
      return true;
    }
    case "key_press": {
      if (typeof command.key !== "string" || !ALLOWED_STREAM_KEYS.has(command.key)) {
        return false;
      }
      await page.keyboard.press(command.key);
      return true;
    }
    case "insert_text": {
      if (
        typeof command.text !== "string" ||
        command.text.length === 0 ||
        command.text.length > MAX_STREAM_TEXT_LEN ||
        STREAM_CONTROL_CHARS.test(command.text)
      ) {
        return false;
      }
      await page.keyboard.insertText(command.text);
      return true;
    }
    case "select_all": {
      const mod = process.platform === "darwin" ? "Meta" : "Control";
      await page.keyboard.press(`${mod}+a`);
      return true;
    }
    case "reload": {
      await page.reload({ waitUntil: "domcontentloaded", timeout: 15_000 });
      return true;
    }
    default:
      return false;
  }
}

export async function attachStreamBridge({
  context,
  page,
  stdinStream = process.stdin,
  emitLine,
  onCancel,
  signal,
  initialFallbackMs = 800,
  dispatchFn = dispatchStreamInput,
}) {
  let activePage = page;
  let cdp = null;
  let seq = 0;
  let emittedAnyFrame = false;
  let disposed = false;
  let fallbackTimer = null;
  let lineBuffer = "";
  let inputQueue = Promise.resolve();

  const clearFallbackTimer = () => {
    if (fallbackTimer) {
      clearTimeout(fallbackTimer);
      fallbackTimer = null;
    }
  };

  const emitFrame = (base64Data) => {
    if (disposed || signal?.aborted || typeof base64Data !== "string" || base64Data.length === 0) {
      return;
    }
    emittedAnyFrame = true;
    clearFallbackTimer();
    seq += 1;
    emitLine({
      type: "frame",
      seq,
      width: STREAM_VIEWPORT.width,
      height: STREAM_VIEWPORT.height,
      data: base64Data,
    });
  };

  const startOnPage = async (targetPage) => {
    if (disposed || !targetPage) return;
    activePage = targetPage;
    if (cdp) {
      const oldCdp = cdp;
      cdp = null;
      await oldCdp.send("Page.stopScreencast").catch(() => {});
      await oldCdp.detach?.().catch(() => {});
    }
    if (disposed || typeof context.newCDPSession !== "function") return;
    const session = await context.newCDPSession(targetPage);
    if (disposed) {
      await session.detach?.().catch(() => {});
      return;
    }
    cdp = session;
    session.on?.("Page.screencastFrame", async (payload) => {
      if (payload?.sessionId !== undefined) {
        await session.send("Page.screencastFrameAck", { sessionId: payload.sessionId }).catch(() => {});
      }
      emitFrame(payload?.data);
    });
    await session.send("Page.startScreencast", {
      format: "jpeg",
      quality: 75,
      maxWidth: STREAM_VIEWPORT.width,
      maxHeight: STREAM_VIEWPORT.height,
      everyNthFrame: 1,
    });
    if (!emittedAnyFrame) {
      clearFallbackTimer();
      fallbackTimer = setTimeout(async () => {
        fallbackTimer = null;
        if (disposed || signal?.aborted || emittedAnyFrame) return;
        try {
          const buf = await activePage.screenshot({ type: "jpeg", quality: 75 });
          if (buf?.length) emitFrame(Buffer.from(buf).toString("base64"));
        } catch {
          // 页面切换或关闭期间忽略兜底截图失败。
        }
      }, initialFallbackMs);
      fallbackTimer.unref?.();
    }
  };

  const onNewPage = (newPage) => {
    if (!disposed) {
      void startOnPage(newPage).catch(() => {});
    }
  };

  const onData = (chunk) => {
    if (disposed || signal?.aborted) return;
    const text = typeof chunk === "string" ? chunk : Buffer.from(chunk).toString("utf8");
    if (lineBuffer.length + text.length > MAX_STREAM_LINE_BYTES * 8) {
      lineBuffer = "";
      return;
    }
    lineBuffer += text;
    let newlineIdx = lineBuffer.indexOf("\n");
    while (newlineIdx !== -1) {
      const rawLine = lineBuffer.slice(0, newlineIdx).trim();
      lineBuffer = lineBuffer.slice(newlineIdx + 1);
      newlineIdx = lineBuffer.indexOf("\n");
      if (!rawLine || rawLine.length > MAX_STREAM_LINE_BYTES) continue;
      let command;
      try {
        command = JSON.parse(rawLine);
      } catch {
        continue;
      }
      if (!command || typeof command !== "object") continue;
      if (command.type === "cancel") {
        onCancel?.();
        return;
      }
      inputQueue = inputQueue
        .then(async () => {
          if (disposed || signal?.aborted) return;
          await dispatchFn(activePage, command);
        })
        .catch(() => {});
    }
  };

  context.on?.("page", onNewPage);
  stdinStream?.on?.("data", onData);
  await startOnPage(page).catch(() => {});

  return {
    async dispose() {
      if (disposed) return;
      disposed = true;
      clearFallbackTimer();
      context.off?.("page", onNewPage);
      stdinStream?.off?.("data", onData);
      if (cdp) {
        const currentCdp = cdp;
        cdp = null;
        await currentCdp.send("Page.stopScreencast").catch(() => {});
        await currentCdp.detach?.().catch(() => {});
      }
    },
  };
}

async function defaultWait(ms, signal) {
  try {
    await delay(ms, undefined, { signal });
  } catch {
    // 浏览器窗口或进程收到终止信号时提前结束等待。
  }
}

function raceWithAbort(promise, abortSignal) {
  if (!abortSignal) return promise;
  if (abortSignal.aborted) {
    Promise.resolve(promise).catch(() => {});
    return Promise.reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
  }
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      Promise.resolve(promise).catch(() => {});
      reject(Object.assign(new Error("Aborted"), { name: "AbortError" }));
    };
    abortSignal.addEventListener("abort", onAbort, { once: true });
    Promise.resolve(promise).then(
      (value) => {
        abortSignal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error) => {
        abortSignal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

export async function runInteractiveLoginFlow({
  context,
  page,
  timeoutMs = DEFAULT_INTERACTIVE_TIMEOUT_MS,
  pollIntervalMs = DEFAULT_POLL_INTERVAL_MS,
  nowSecFn = () => Date.now() / 1000,
  nowMsFn = () => Date.now(),
  waitFn = defaultWait,
  signal,
} = {}) {
  let closed = false;
  const abort = new AbortController();
  const onExternalAbort = () => abort.abort();
  if (signal) {
    if (signal.aborted) abort.abort();
    else signal.addEventListener("abort", onExternalAbort, { once: true });
  }
  const onContextClose = () => {
    closed = true;
    abort.abort();
  };
  context.once?.("close", onContextClose);

  const isCancelled = () => closed || Boolean(signal?.aborted) || abort.signal.aborted;

  const checkCandidatePages = async () => {
    if (isCancelled()) {
      return { closed: true, cookies: null };
    }
    const openPages = typeof context.pages === "function" ? context.pages() : [page];
    if (openPages.length === 0) {
      return { closed: true, cookies: null };
    }
    const authPages = openPages.filter((candidate) => {
      try {
        return isZjwAuthenticatedPageUrl(candidate.url());
      } catch {
        return false;
      }
    });
    if (authPages.length === 0) {
      return { closed: false, cookies: null };
    }
    const nowSec = nowSecFn();
    let currentCookies = [];
    try {
      currentCookies = selectCookies(await raceWithAbort(context.cookies(), abort.signal));
    } catch {
      return isCancelled() ? { closed: true, cookies: null } : { closed: false, cookies: null };
    }
    if (isCancelled()) {
      return { closed: true, cookies: null };
    }
    if (!hasLiveUserToken(currentCookies, nowSec)) {
      return { closed: false, cookies: null };
    }
    for (const authPage of authPages) {
      if (isCancelled()) {
        return { closed: true, cookies: null };
      }
      let probe;
      try {
        probe = await raceWithAbort(probePageSession(context, authPage, nowSec), abort.signal);
      } catch {
        return isCancelled() ? { closed: true, cookies: null } : { closed: false, cookies: null };
      }
      if (isCancelled()) {
        return { closed: true, cookies: null };
      }
      if (probe.ok) {
        return { closed: false, cookies: probe.cookies };
      }
    }
    return { closed: false, cookies: null };
  };

  try {
    if (isCancelled()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }
    try {
      await raceWithAbort(
        page.goto(LOGIN_URL, { waitUntil: "domcontentloaded", timeout: 30_000 }),
        abort.signal,
      );
    } catch {
      if (isCancelled()) {
        return { outcome: "cancelled", reason: "window_closed" };
      }
      return { outcome: "failed", reason: "login_failed" };
    }
    if (isCancelled()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }

    const deadline = nowMsFn() + timeoutMs;
    while (nowMsFn() <= deadline) {
      const check = await checkCandidatePages();
      if (check.closed) {
        return { outcome: "cancelled", reason: "window_closed" };
      }
      if (check.cookies) {
        return { outcome: "authenticated", reason: null, cookies: check.cookies };
      }
      const remaining = deadline - nowMsFn();
      if (remaining <= 0) break;
      await waitFn(Math.min(pollIntervalMs, remaining), abort.signal);
      if (isCancelled()) {
        return { outcome: "cancelled", reason: "window_closed" };
      }
    }

    const finalCheck = await checkCandidatePages();
    if (finalCheck.closed || isCancelled()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }
    if (finalCheck.cookies) {
      return { outcome: "authenticated", reason: null, cookies: finalCheck.cookies };
    }
    return { outcome: "timeout", reason: "login_timeout" };
  } finally {
    if (signal) {
      signal.removeEventListener("abort", onExternalAbort);
    }
    context.off?.("close", onContextClose);
  }
}

async function captureCookiesInteractiveTty(profileDir) {
  // 避免 Playwright 协议调试输出和 Selenium 远程启动覆盖本机交互。
  for (const key of ["DEBUG", "DEBUG_FILE", "PWDEBUG", "SELENIUM_REMOTE_URL"]) delete process.env[key];
  ensurePrivateDir(profileDir);
  let context;
  try {
    const { chromium } = await import("playwright");
    context = await chromium.launchPersistentContext(profileDir, {
      headless: false,
      acceptDownloads: false,
    });
    const page = context.pages()[0] ?? (await context.newPage());
    await page.goto(`https://${PAGE_HOST}/`, { waitUntil: "domcontentloaded", timeout: 30_000 });
    const input = createInterface({ input: process.stdin, output: process.stdout });
    const abort = new AbortController();
    context.once("close", () => abort.abort());
    input.once("close", () => abort.abort());
    let answer;
    try {
      answer = await input.question(
        "请在浏览器中手动登录并完成网站校验。确认已登录后，在此输入 y 并回车 [y/N]：",
        { signal: abort.signal },
      );
    } catch {
      throw new LoginCookieError("浏览器或终端已关闭，未保存登录态。");
    } finally {
      input.close();
    }
    if (answer.trim().toLowerCase() !== "y") return null;
    const cookies = selectCookies(await context.cookies());
    if (!cookies.some(({ domain }) => domain === PAGE_HOST)) {
      throw new LoginCookieError("没有找到可保存的组卷网 Cookie，请完成登录后重试。");
    }
    return cookies;
  } catch (error) {
    if (error instanceof LoginCookieError) throw error;
    throw new LoginCookieError("无法打开组卷网登录窗口或读取登录态。请检查本机 Playwright Chromium 和网络后重试。");
  } finally {
    if (context) await context.close().catch(() => {});
  }
}

export async function captureCookiesAuto(
  profileDir,
  cookieTarget,
  timeoutMs,
  {
    watchStdin = false,
    stream = false,
    emitLine = (obj) => {
      process.stdout.write(`${JSON.stringify(obj)}\n`);
    },
    attachBridgeFn = attachStreamBridge,
    launchContextFn,
    runFlowFn = runInteractiveLoginFlow,
    writeCookieFn = writeCookieFile,
    stdinStream = process.stdin,
    processObj = process,
    ensureDirFn = ensurePrivateDir,
    closeTimeoutMs = 2500,
  } = {},
) {
  for (const key of ["DEBUG", "DEBUG_FILE", "PWDEBUG", "SELENIUM_REMOTE_URL"]) {
    delete processObj.env?.[key];
  }
  ensureDirFn(profileDir);
  const shutdown = new AbortController();
  const onSignal = () => shutdown.abort();
  const isAborted = () =>
    shutdown.signal.aborted ||
    (watchStdin && Boolean(stdinStream.readableEnded || stdinStream.destroyed));

  processObj.once?.("SIGTERM", onSignal);
  processObj.once?.("SIGINT", onSignal);
  if (watchStdin) {
    if (stdinStream.readableEnded || stdinStream.destroyed) {
      onSignal();
    } else {
      stdinStream.once?.("end", onSignal);
      stdinStream.once?.("close", onSignal);
      stdinStream.resume?.();
    }
  }

  try {
    if (isAborted()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }

    let context;
    try {
      if (launchContextFn) {
        context = await launchContextFn(profileDir);
      } else {
        const { chromium } = await import("playwright");
        const launchOptions = buildPersistentContextOptions({ headless: stream });
        context = await chromium.launchPersistentContext(profileDir, launchOptions);
      }
    } catch {
      return isAborted()
        ? { outcome: "cancelled", reason: "window_closed" }
        : { outcome: "failed", reason: "browser_launch_failed" };
    }

    let result;
    let closeStatus = "failed";
    let streamBridge = null;
    try {
      if (isAborted()) {
        result = { outcome: "cancelled", reason: "window_closed" };
      } else {
        const page = context.pages()[0] ?? (await context.newPage());
        if (stream) {
          streamBridge = await attachBridgeFn({
            context,
            page,
            stdinStream,
            emitLine,
            onCancel: onSignal,
            signal: shutdown.signal,
          });
        }
        result = await runFlowFn({
          context,
          page,
          timeoutMs,
          signal: shutdown.signal,
        });
      }
    } catch {
      result = isAborted()
        ? { outcome: "cancelled", reason: "window_closed" }
        : { outcome: "failed", reason: "login_failed" };
    } finally {
      if (streamBridge) {
        await streamBridge.dispose().catch(() => {});
      }
      let closeTimer;
      const closePromise = Promise.resolve()
        .then(() => context.close())
        .then(
          () => "closed",
          () => "failed",
        );
      try {
        closeStatus = await Promise.race([
          closePromise,
          new Promise((resolve) => {
            closeTimer = setTimeout(() => resolve("timeout"), closeTimeoutMs);
            closeTimer.unref?.();
          }),
        ]);
      } finally {
        if (closeTimer) clearTimeout(closeTimer);
      }
    }

    if (isAborted()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }
    if (result.outcome !== "authenticated") {
      return { outcome: result.outcome, reason: result.reason ?? "login_failed" };
    }
    if (closeStatus !== "closed") {
      return { outcome: "failed", reason: "login_failed" };
    }
    try {
      writeCookieFn(cookieTarget, { cookies: result.cookies });
    } catch {
      return isAborted()
        ? { outcome: "cancelled", reason: "window_closed" }
        : { outcome: "failed", reason: "cookie_write_failed" };
    }
    if (isAborted()) {
      return { outcome: "cancelled", reason: "window_closed" };
    }
    return { outcome: "authenticated", reason: null };
  } finally {
    processObj.off?.("SIGTERM", onSignal);
    processObj.off?.("SIGINT", onSignal);
    if (watchStdin) {
      stdinStream.off?.("end", onSignal);
      stdinStream.off?.("close", onSignal);
      stdinStream.pause?.();
    }
  }
}

function sanitizeAutoOutput(result) {
  return {
    outcome: result.outcome,
    reason: result.reason ?? null,
  };
}

async function main() {
  let args;
  try {
    args = parseArgs({
      options: {
        out: { type: "string" },
        profile: { type: "string" },
        "timeout-ms": { type: "string" },
        auto: { type: "boolean" },
        stream: { type: "boolean" },
        "watch-stdin": { type: "boolean" },
        json: { type: "boolean" },
        help: { type: "boolean", short: "h" },
      },
    }).values;
    if (args.out !== undefined && !args.out.trim()) throw new Error();
    if (args.profile !== undefined && !args.profile.trim()) throw new Error();
  } catch {
    throw new LoginCookieError(
      "用法：node scripts/zjw/login-cookie.mjs [--out <path>] [--profile <dir>] [--auto] [--stream] [--watch-stdin] [--json] [--timeout-ms <ms>]",
    );
  }
  if (args.help) {
    console.log(
      "用法：node scripts/zjw/login-cookie.mjs [--out <path>] [--profile <dir>] [--auto] [--stream] [--watch-stdin] [--json] [--timeout-ms <ms>]",
    );
    return;
  }

  const autoMode = Boolean(args.auto);
  const streamMode = Boolean(args.stream);
  const watchStdin = Boolean(args["watch-stdin"]);
  const timeoutMs = args["timeout-ms"]
    ? Number.parseInt(args["timeout-ms"], 10)
    : DEFAULT_INTERACTIVE_TIMEOUT_MS;
  if (
    !Number.isFinite(timeoutMs) ||
    timeoutMs < MIN_INTERACTIVE_TIMEOUT_MS ||
    timeoutMs > MAX_INTERACTIVE_TIMEOUT_MS
  ) {
    throw new LoginCookieError("timeout-ms 参数超出允许范围。");
  }

  if (!autoMode && !process.stdin.isTTY) {
    throw new LoginCookieError("请在交互式终端运行组卷网续登脚本。");
  }

  const config = readBackendEnv();
  const target = resolveCookiePath({
    out: args.out,
    envPath: process.env.ZJW_COOKIE_FILE,
    dotenvPath: config.ZJW_COOKIE_FILE,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });
  const profileDir = resolveProfileDir({
    profile: args.profile,
    envPath: process.env.ZJW_BROWSER_PROFILE_DIR,
    dotenvPath: config.ZJW_BROWSER_PROFILE_DIR,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });

  if (autoMode) {
    const safe = sanitizeAutoOutput(
      await captureCookiesAuto(profileDir, target, timeoutMs, { watchStdin, stream: streamMode }),
    );
    const payload = streamMode ? { type: "result", ...safe } : safe;
    const line =
      args.json || streamMode
        ? JSON.stringify(payload)
        : safe.outcome === "authenticated"
          ? "组卷网登录态已自动保存并关闭窗口。"
          : `登录未完成：${safe.outcome}${safe.reason ? ` (${safe.reason})` : ""}`;
    const exitCode = safe.outcome === "failed" ? 1 : 0;
    process.stdout.write(`${line}\n`, () => process.exit(exitCode));
    return;
  }

  const cookies = await captureCookiesInteractiveTty(profileDir);
  if (!cookies) {
    console.log("已取消保存组卷网登录态。");
    return;
  }
  writeCookieFile(target, { cookies });
  console.log("组卷网登录态已保存。请在系统设置中点击「立即检测」。");
  const configuredTarget = config.ZJW_COOKIE_FILE?.trim();
  if (!configuredTarget || resolve(ROOT_DIR, "backend", configuredTarget) !== target) {
    console.log("请将 backend/.env 中的 ZJW_COOKIE_FILE 指向本次输出文件。使用默认输出时可填写 ../.runtime/zjw-cookie.json。");
  }
  if (!config.ZJW_COOKIE_OWNER_ID?.trim()) {
    console.log("请在 backend/.env 设置 ZJW_COOKIE_OWNER_ID 为 MathAgent 中登录态归属用户的 UUID。");
  }
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  main().catch((error) => {
    const message = error instanceof LoginCookieError ? error.message : "组卷网续登脚本执行失败。";
    if (process.argv.includes("--stream")) {
      console.log(JSON.stringify({ type: "result", outcome: "failed", reason: "login_failed" }));
    } else if (process.argv.includes("--json")) {
      console.log(JSON.stringify({ outcome: "failed", reason: "login_failed" }));
    } else {
      console.error(message);
    }
    process.exitCode = 1;
  });
}
