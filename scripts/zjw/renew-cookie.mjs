import { resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import {
  ensurePrivateDir,
  LoginCookieError,
  readBackendEnv,
  readCredentialsFile,
  resolveCookiePath,
  resolveCredentialsPath,
  resolveProfileDir,
  ROOT_DIR,
  writeCookieFile,
} from "./session-files.mjs";
import {
  ALLOWED_LOGIN_ORIGINS,
  buildPersistentContextOptions,
  HOME_URL,
  hasLiveUserToken,
  isTrustedCredentialLoginUrl,
  isTrustedUserProbeUrl,
  isZjwAuthenticatedPageUrl,
  LOGIN_URL,
  parseUserProbeBody,
  probePageSession,
} from "./session-probe.mjs";

export {
  hasLiveUserToken,
  isTrustedCredentialLoginUrl,
  isTrustedUserProbeUrl,
  isZjwAuthenticatedPageUrl,
  parseUserProbeBody,
};

const CAPTCHA_TEXT = /拖动滑块|完成拼图|按顺序点击|请完成安全验证|安全验证|人机验证|行为验证|图形验证码|请输入图片验证码|短信验证|手机安全验证|captcha/i;
const WAF_HTML = /aliyun_waf_|acw_sc__v2/i;
const QUESTION_HTML = /exam-item__cnt|tk-quest-item|zjw-question/i;
const INVALID_CREDENTIAL_TEXT = /密码错误|账号或密码|用户名或密码|账号不存在|用户名不存在|账号已锁定|账号被禁用|密码不正确|登录失败/;
const GEETEST_PANEL_TIMEOUT_MS = 4000;

async function fillAndSubmitCredentialsSafely({
  page,
  credentials,
  usernameField,
  passwordField,
  submitBtn,
}) {
  let untrustedNav = false;
  let submitting = false;
  let routeInstalled = false;

  const isAllowedNavUrl = (rawUrl) => {
    if (!submitting) {
      return isTrustedCredentialLoginUrl(rawUrl);
    }
    try {
      const parsed = new URL(rawUrl);
      return (
        parsed.protocol === "https:" &&
        ALLOWED_LOGIN_ORIGINS.has(parsed.origin) &&
        !parsed.username &&
        !parsed.password
      );
    } catch {
      return false;
    }
  };

  const routeGuard = async (route) => {
    const req = route.request();
    const isMainNav =
      typeof req.isNavigationRequest === "function" &&
      req.isNavigationRequest() &&
      (typeof page.mainFrame !== "function" || req.frame?.() === page.mainFrame());
    if (isMainNav && !isAllowedNavUrl(req.url())) {
      untrustedNav = true;
      await route.abort("blockedbyclient");
      return;
    }
    await route.continue();
  };

  const assertHandleTrusted = async (handle) => {
    if (untrustedNav || !isTrustedCredentialLoginUrl(page.url())) {
      return false;
    }
    if (typeof handle.evaluate === "function") {
      const docUrl = await handle.evaluate(
        (el) => el?.ownerDocument?.defaultView?.location?.href ?? "",
      );
      if (!isTrustedCredentialLoginUrl(docUrl)) {
        untrustedNav = true;
        return false;
      }
    }
    return true;
  };

  if (typeof page.route === "function") {
    await page.route("**/*", routeGuard);
    routeInstalled = true;
  }

  let userHandle = null;
  let passHandle = null;
  let submitHandle = null;
  try {
    const hasHandles =
      typeof usernameField.elementHandle === "function" &&
      typeof passwordField.elementHandle === "function" &&
      typeof submitBtn.elementHandle === "function";
    if (hasHandles) {
      userHandle = await usernameField.elementHandle({ timeout: 2000 });
      passHandle = await passwordField.elementHandle({ timeout: 2000 });
      submitHandle = await submitBtn.elementHandle({ timeout: 2000 });
      if (!userHandle || !passHandle || !submitHandle) {
        return {
          ok: false,
          reason:
            untrustedNav || !isTrustedCredentialLoginUrl(page.url())
              ? "untrusted_login_origin"
              : "renew_failed",
        };
      }
      if (!(await assertHandleTrusted(userHandle))) {
        return { ok: false, reason: "untrusted_login_origin" };
      }
      await userHandle.fill(credentials.username);
      if (!(await assertHandleTrusted(passHandle))) {
        return { ok: false, reason: "untrusted_login_origin" };
      }
      await passHandle.fill(credentials.password);
      if (!(await assertHandleTrusted(submitHandle))) {
        return { ok: false, reason: "untrusted_login_origin" };
      }
      submitting = true;
      await submitHandle.click();
      return { ok: true, reason: null };
    }

    if (untrustedNav || !isTrustedCredentialLoginUrl(page.url())) {
      return { ok: false, reason: "untrusted_login_origin" };
    }
    await usernameField.fill(credentials.username);
    if (untrustedNav || !isTrustedCredentialLoginUrl(page.url())) {
      return { ok: false, reason: "untrusted_login_origin" };
    }
    await passwordField.fill(credentials.password);
    if (untrustedNav || !isTrustedCredentialLoginUrl(page.url())) {
      return { ok: false, reason: "untrusted_login_origin" };
    }
    submitting = true;
    await submitBtn.click();
    return { ok: true, reason: null };
  } catch {
    if (untrustedNav || !isTrustedCredentialLoginUrl(page.url())) {
      return { ok: false, reason: "untrusted_login_origin" };
    }
    return { ok: false, reason: "renew_failed" };
  } finally {
    await Promise.allSettled([
      userHandle?.dispose?.(),
      passHandle?.dispose?.(),
      submitHandle?.dispose?.(),
    ]);
    if (routeInstalled && typeof page.unroute === "function") {
      await page.unroute("**/*", routeGuard).catch(() => {});
    }
  }
}

export function detectLoginObstacle({
  url = "",
  visibleText = "",
  html = "",
  geetestInteractiveVisible = false,
  geetestPanelVisibleMs = 0,
  errorText = "",
} = {}) {
  const isNormalQuestionPage = QUESTION_HTML.test(html) && isZjwAuthenticatedPageUrl(url);
  if (
    geetestInteractiveVisible ||
    geetestPanelVisibleMs >= GEETEST_PANEL_TIMEOUT_MS ||
    CAPTCHA_TEXT.test(visibleText) ||
    (WAF_HTML.test(html) && !isNormalQuestionPage)
  ) {
    return { outcome: "manual_required", reason: "captcha_required" };
  }
  if (INVALID_CREDENTIAL_TEXT.test(errorText) || INVALID_CREDENTIAL_TEXT.test(visibleText)) {
    return { outcome: "failed", reason: "credentials_invalid" };
  }
  return null;
}

async function collectPageSignals(page) {
  if (typeof page.collectRenewalSignals === "function") {
    return await page.collectRenewalSignals();
  }
  try {
    return await page.evaluate(() => {
      const isVisible = (element) => {
        if (!element) return false;
        const style = window.getComputedStyle(element);
        if (style.display === "none" || style.visibility === "hidden") return false;
        if (Number.parseFloat(style.opacity || "1") <= 0) return false;
        return element.offsetWidth > 0 || element.offsetHeight > 0 || element.getClientRects().length > 0;
      };
      const geetestPanelVisible = Array.from(document.querySelectorAll(".geetest_panel")).some(isVisible);
      const interactiveSelectors = [
        ".geetest_box",
        ".geetest_popup_box",
        ".geetest_slider",
        ".geetest_canvas_img",
        ".geetest_item_img",
        ".geetest_holder",
        ".geetest_panel_error",
      ].join(",");
      const geetestInteractiveVisible = Array.from(
        document.querySelectorAll(interactiveSelectors),
      ).some(isVisible);
      const errorText = Array.from(
        document.querySelectorAll(".error-msg, .err-msg, .error-tip, .tips-error, .form-error, .login-error, #errMsg, [class*='error']"),
      )
        .filter(isVisible)
        .map((node) => (node.textContent || "").trim())
        .filter(Boolean)
        .join(" ");
      return {
        visibleText: (document.body?.innerText || "").slice(0, 8192),
        html: (document.documentElement?.outerHTML || "").slice(0, 32768),
        geetestPanelVisible,
        geetestInteractiveVisible,
        errorText,
      };
    });
  } catch {
    return {
      visibleText: "",
      html: "",
      geetestPanelVisible: false,
      geetestInteractiveVisible: false,
      errorText: "",
    };
  }
}

async function defaultPromptHandoff(context, page) {
  const input = createInterface({ input: process.stdin, output: process.stdout });
  const abort = new AbortController();
  context.once?.("close", () => abort.abort());
  input.once("close", () => abort.abort());
  try {
    const answer = await input.question(
      "检测到登录校验或需人工确认，请在浏览器窗口完成后输入 y 并回车 [y/N]：",
      { signal: abort.signal },
    );
    return answer.trim().toLowerCase() === "y";
  } catch {
    return false;
  } finally {
    input.close();
  }
}

async function waitForAuthenticatedOrForm(page, waitFn, pollIntervalMs, nowMsFn) {
  const deadline = nowMsFn() + 5000;
  while (nowMsFn() <= deadline) {
    if (isZjwAuthenticatedPageUrl(page.url())) return "authenticated";
    try {
      if (await page.locator("#username").first().isVisible()) return "form";
      if (await page.locator("button.scan-entry-item", { hasText: "账号密码登录" }).first().isVisible()) return "scan_tab";
      if (await page.locator("#pwdlogin").first().isVisible()) return "scan_tab";
    } catch {
      // 页面重定向过程中 DOM 可能短暂不可用，等待下轮轮询。
    }
    await waitFn(pollIntervalMs);
  }
  return isZjwAuthenticatedPageUrl(page.url()) ? "authenticated" : "unknown";
}

export async function runRenewalFlow({
  context,
  page,
  credentials = null,
  interactiveHandoff = false,
  timeoutMs = 25_000,
  pollIntervalMs = 300,
  nowSecFn = () => Date.now() / 1000,
  nowMsFn = () => Date.now(),
  waitFn = (ms) => page.waitForTimeout(ms),
  promptHandoffFn = defaultPromptHandoff,
} = {}) {
  const tryHandoff = async () => {
    if (!interactiveHandoff || !promptHandoffFn) return null;
    const confirmed = await promptHandoffFn(context, page);
    if (!confirmed) return { outcome: "manual_required", reason: "captcha_required" };
    if (!isZjwAuthenticatedPageUrl(page.url())) {
      await page.goto(HOME_URL, { waitUntil: "domcontentloaded", timeout: 20_000 }).catch(() => {});
    }
    const check = await probePageSession(context, page, nowSecFn());
    if (check.ok) return { outcome: "renewed_from_profile", reason: null, cookies: check.cookies };
    return { outcome: "manual_required", reason: "captcha_required" };
  };

  // 阶段一：优先复用持久化浏览器配置或 SSO 会话静默恢复。
  await page.goto(HOME_URL, { waitUntil: "domcontentloaded", timeout: 20_000 });
  const initialProbe = await probePageSession(context, page, nowSecFn());
  if (initialProbe.ok) {
    return { outcome: "renewed_from_profile", reason: null, cookies: initialProbe.cookies };
  }

  await page.goto(LOGIN_URL, { waitUntil: "domcontentloaded", timeout: 20_000 });
  const entryState = await waitForAuthenticatedOrForm(page, waitFn, pollIntervalMs, nowMsFn);
  if (entryState === "authenticated") {
    const ssoProbe = await probePageSession(context, page, nowSecFn());
    if (ssoProbe.ok) {
      return { outcome: "renewed_from_profile", reason: null, cookies: ssoProbe.cookies };
    }
  }

  // 阶段二：无有效会话时检查凭据并切换到账密登录。
  if (!credentials) {
    const handoffResult = await tryHandoff();
    if (handoffResult) return handoffResult;
    return { outcome: "failed", reason: "credentials_unconfigured" };
  }

  if (!isTrustedCredentialLoginUrl(page.url())) {
    return { outcome: "failed", reason: "untrusted_login_origin" };
  }

  const preSignals = await collectPageSignals(page);
  const preObstacle = detectLoginObstacle({ url: page.url(), ...preSignals });
  if (preObstacle?.outcome === "manual_required") {
    return (await tryHandoff()) ?? preObstacle;
  }

  const usernameField = page.locator("#username").first();
  if (!(await usernameField.isVisible().catch(() => false))) {
    const switchBtn = page.locator("button.scan-entry-item", { hasText: "账号密码登录" }).first();
    if (await switchBtn.isVisible().catch(() => false)) {
      await switchBtn.click();
    } else {
      const legacyBtn = page.locator("#pwdlogin").first();
      if (await legacyBtn.isVisible().catch(() => false)) {
        await legacyBtn.click();
      }
    }
    await waitFn(Math.min(pollIntervalMs, 300));
  }

  if (!isTrustedCredentialLoginUrl(page.url())) {
    return { outcome: "failed", reason: "untrusted_login_origin" };
  }

  const userVisible = await usernameField.isVisible().catch(() => false);
  const passwordField = page.locator("#password").first();
  const passVisible = await passwordField.isVisible().catch(() => false);
  if (!userVisible || !passVisible) {
    const signals = await collectPageSignals(page);
    const obstacle = detectLoginObstacle({ url: page.url(), ...signals });
    if (obstacle?.outcome === "manual_required") {
      return (await tryHandoff()) ?? obstacle;
    }
    return obstacle ?? { outcome: "failed", reason: "renew_failed" };
  }

  const submitBtn = page.locator("#accountLoginBtn").first();
  if (!(await submitBtn.isVisible().catch(() => false))) {
    return { outcome: "failed", reason: "renew_failed" };
  }
  const submitted = await fillAndSubmitCredentialsSafely({
    page,
    credentials,
    usernameField,
    passwordField,
    submitBtn,
  });
  if (!submitted.ok) {
    return { outcome: "failed", reason: submitted.reason };
  }

  // 阶段三：有界轮询结果；遇到人机验证立即停止自动化。
  const deadline = nowMsFn() + timeoutMs;
  let geetestPanelVisibleSince = null;
  while (nowMsFn() <= deadline) {
    if (isZjwAuthenticatedPageUrl(page.url())) {
      const afterProbe = await probePageSession(context, page, nowSecFn());
      if (afterProbe.ok) {
        return { outcome: "renewed_by_password", reason: null, cookies: afterProbe.cookies };
      }
    }
    const signals = await collectPageSignals(page);
    if (signals.geetestPanelVisible) {
      if (geetestPanelVisibleSince === null) geetestPanelVisibleSince = nowMsFn();
    } else {
      geetestPanelVisibleSince = null;
    }
    const geetestPanelVisibleMs =
      geetestPanelVisibleSince === null ? 0 : nowMsFn() - geetestPanelVisibleSince;
    const obstacle = detectLoginObstacle({
      url: page.url(),
      ...signals,
      geetestPanelVisibleMs,
    });
    if (obstacle) {
      if (obstacle.outcome === "manual_required") {
        return (await tryHandoff()) ?? obstacle;
      }
      return obstacle;
    }
    await waitFn(pollIntervalMs);
  }

  if (isZjwAuthenticatedPageUrl(page.url())) {
    const finalProbe = await probePageSession(context, page, nowSecFn());
    if (finalProbe.ok) {
      return { outcome: "renewed_by_password", reason: null, cookies: finalProbe.cookies };
    }
  }
  return { outcome: "failed", reason: "renew_failed" };
}

function sanitizeOutput(result) {
  return {
    outcome: result.outcome,
    reason: result.reason ?? null,
  };
}

export function loadRenewalCredentials({
  noCredentials = false,
  credentialsFile,
  envPath,
  dotenvPath,
  cwd = process.cwd(),
  rootDir = ROOT_DIR,
} = {}) {
  if (noCredentials && credentialsFile !== undefined) {
    throw new LoginCookieError("no-credentials 与 credentials-file 参数不能同时使用。");
  }
  if (noCredentials) {
    return { credentials: null, credentialsUnsafe: false };
  }
  const credentialsPath = resolveCredentialsPath({
    out: credentialsFile,
    envPath,
    dotenvPath,
    cwd,
    rootDir,
  });
  try {
    return { credentials: readCredentialsFile(credentialsPath), credentialsUnsafe: false };
  } catch (error) {
    if (error?.code !== "ENOENT") {
      // 权限不安全或格式损坏时不加载，仍尝试浏览器档案恢复，但若失败不伪装为未配置。
      return { credentials: null, credentialsUnsafe: true };
    }
    return { credentials: null, credentialsUnsafe: false };
  }
}

async function main() {
  let args;
  try {
    args = parseArgs({
      options: {
        "cookie-file": { type: "string" },
        "credentials-file": { type: "string" },
        "no-credentials": { type: "boolean" },
        "profile-dir": { type: "string" },
        "timeout-ms": { type: "string" },
        headed: { type: "boolean" },
        interactive: { type: "boolean" },
        json: { type: "boolean" },
        help: { type: "boolean", short: "h" },
      },
    }).values;
  } catch {
    throw new LoginCookieError("用法：node scripts/zjw/renew-cookie.mjs [--cookie-file <path>] [--credentials-file <path> | --no-credentials] [--profile-dir <dir>] [--headed] [--interactive] [--json]");
  }
  if (args.help) {
    console.log("用法：node scripts/zjw/renew-cookie.mjs [--cookie-file <path>] [--credentials-file <path> | --no-credentials] [--profile-dir <dir>] [--headed] [--interactive] [--json]");
    return;
  }
  if (args["no-credentials"] && args["credentials-file"] !== undefined) {
    throw new LoginCookieError("no-credentials 与 credentials-file 参数不能同时使用。");
  }
  const timeoutMs = args["timeout-ms"] ? Number.parseInt(args["timeout-ms"], 10) : 25_000;
  if (!Number.isFinite(timeoutMs) || timeoutMs < 1000 || timeoutMs > 120_000) {
    throw new LoginCookieError("timeout-ms 参数超出允许范围。");
  }
  const interactive = Boolean(args.interactive);
  if (interactive && !process.stdin.isTTY) {
    throw new LoginCookieError("交互交接模式必须在交互式终端运行。");
  }

  for (const key of ["DEBUG", "DEBUG_FILE", "PWDEBUG", "SELENIUM_REMOTE_URL"]) delete process.env[key];
  const config = readBackendEnv();
  const cookiePath = resolveCookiePath({
    out: args["cookie-file"],
    envPath: process.env.ZJW_COOKIE_FILE,
    dotenvPath: config.ZJW_COOKIE_FILE,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });
  const profileDir = resolveProfileDir({
    profile: args["profile-dir"],
    envPath: process.env.ZJW_BROWSER_PROFILE_DIR,
    dotenvPath: config.ZJW_BROWSER_PROFILE_DIR,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });

  const { credentials, credentialsUnsafe } = loadRenewalCredentials({
    noCredentials: Boolean(args["no-credentials"]),
    credentialsFile: args["credentials-file"],
    envPath: process.env.ZJW_CREDENTIALS_FILE,
    dotenvPath: config.ZJW_CREDENTIALS_FILE,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });

  ensurePrivateDir(profileDir);
  let context;
  let result = { outcome: "failed", reason: "renew_failed" };
  try {
    const { chromium } = await import("playwright");
    context = await chromium.launchPersistentContext(
      profileDir,
      buildPersistentContextOptions({ headless: !args.headed }),
    );
    const page = context.pages()[0] ?? (await context.newPage());
    result = await runRenewalFlow({
      context,
      page,
      credentials,
      interactiveHandoff: interactive,
      timeoutMs,
    });
    if (
      credentialsUnsafe &&
      result.outcome === "failed" &&
      result.reason === "credentials_unconfigured"
    ) {
      result = { outcome: "failed", reason: "renew_failed" };
    }
    if (result.outcome === "renewed_from_profile" || result.outcome === "renewed_by_password") {
      writeCookieFile(cookiePath, { cookies: result.cookies });
    }
  } catch (error) {
    if (error instanceof LoginCookieError) throw error;
    result = { outcome: "failed", reason: "renew_failed" };
  } finally {
    if (context) await context.close().catch(() => {});
  }

  const safe = sanitizeOutput(result);
  if (args.json) {
    console.log(JSON.stringify(safe));
  } else {
    console.log(`续登结果：${safe.outcome}${safe.reason ? ` (${safe.reason})` : ""}`);
  }
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  main().catch((error) => {
    const message = error instanceof LoginCookieError ? error.message : "组卷网自动续登执行失败。";
    if (process.argv.includes("--json")) {
      console.log(JSON.stringify({ outcome: "failed", reason: "renew_failed" }));
    } else {
      console.error(message);
    }
    process.exitCode = 1;
  });
}
