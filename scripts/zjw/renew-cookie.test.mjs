import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  chmodSync, lstatSync, mkdtempSync, readdirSync, realpathSync, rmSync, symlinkSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  ensurePrivateDir,
  readCredentialsFile,
  resolveCredentialsPath,
  resolveProfileDir,
  writeCredentialsFile,
} from "./session-files.mjs";
import {
  detectLoginObstacle,
  hasLiveUserToken,
  isTrustedCredentialLoginUrl,
  isTrustedUserProbeUrl,
  isZjwAuthenticatedPageUrl,
  loadRenewalCredentials,
  parseUserProbeBody,
  runRenewalFlow,
} from "./renew-cookie.mjs";
import {
  BROWSER_VIEWPORT,
  buildPersistentContextOptions,
  probePageSession,
} from "./session-probe.mjs";

const NOW_SEC = 1_800_000_000;
const LIVE_TOKEN_COOKIE = {
  domain: "zujuan.xkw.com",
  path: "/",
  name: "user_token",
  value: "sample-token-sentinel",
  expires: NOW_SEC + 3600,
  secure: true,
};
const VALID_PROBE_BODY = 'var isvisitor = false, userinfo = {"UserID": 42, "Name": "tester"};';
const VISITOR_PROBE_BODY = "var isvisitor = true, userinfo = {};";

function temporaryDir(t) {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), "mathagent-zjw-renew-test-")));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function createMockHarness(steps = {}) {
  let currentUrl = "about:blank";
  let currentCookies = steps.initialCookies ?? [];
  let probeText = steps.initialProbeText ?? VISITOR_PROBE_BODY;
  let probeStatus = steps.initialProbeStatus ?? 200;
  let probeUrl = steps.initialProbeUrl ?? "https://zujuan.xkw.com/zujuan-api/user";
  let onScanTab = Boolean(steps.startOnScanTab ?? true);
  let signals = {
    visibleText: "",
    html: "",
    geetestPanelVisible: false,
    geetestInteractiveVisible: false,
    errorText: "",
  };
  let filledUsername = null;
  let filledPassword = null;
  let clickedSelectors = [];
  let pollStep = 0;

  const page = {
    url: () => currentUrl,
    async goto(url) {
      currentUrl = url;
      if (typeof steps.onGoto === "function") {
        const next = steps.onGoto(url, {
          setUrl: (u) => { currentUrl = u; },
          setCookies: (c) => { currentCookies = c; },
          setProbeText: (txt) => { probeText = txt; },
          setProbeStatus: (code) => { probeStatus = code; },
          setProbeUrl: (u) => { probeUrl = u; },
          setSignals: (s) => { signals = { ...signals, ...s }; },
          setScanTab: (flag) => { onScanTab = flag; },
        });
        void next;
      }
    },
    async evaluate() {
      return {
        ok: probeStatus >= 200 && probeStatus < 300,
        status: probeStatus,
        url: probeUrl,
        body: probeStatus >= 200 && probeStatus < 300 ? probeText : "",
      };
    },
    async collectRenewalSignals() {
      if (typeof steps.onPollSignals === "function") {
        steps.onPollSignals(pollStep, {
          setUrl: (u) => { currentUrl = u; },
          setCookies: (c) => { currentCookies = c; },
          setProbeText: (txt) => { probeText = txt; },
          setSignals: (s) => { signals = { ...signals, ...s }; },
        });
        pollStep += 1;
      }
      return signals;
    },
    locator(selector) {
      const make = () => ({
        first() { return this; },
        async isVisible() {
          const isEvilLogin = currentUrl.includes("evil.example");
          if (selector === "#username" || selector === "#password") {
            return (currentUrl.includes("sso.zxxk.com") || isEvilLogin) && !onScanTab;
          }
          if (selector === "button.scan-entry-item" || selector === "#pwdlogin") {
            return (currentUrl.includes("sso.zxxk.com") || isEvilLogin) && onScanTab;
          }
          if (selector === "#accountLoginBtn") {
            return (currentUrl.includes("sso.zxxk.com") || isEvilLogin) && !onScanTab;
          }
          return false;
        },
        async click() {
          clickedSelectors.push(selector);
          if (selector === "button.scan-entry-item" || selector === "#pwdlogin") {
            onScanTab = false;
            if (typeof steps.onTabSwitch === "function") {
              steps.onTabSwitch({
                setUrl: (u) => { currentUrl = u; },
              });
            }
          }
          if (selector === "#accountLoginBtn" && typeof steps.onSubmit === "function") {
            steps.onSubmit({
              setUrl: (u) => { currentUrl = u; },
              setCookies: (c) => { currentCookies = c; },
              setProbeText: (txt) => { probeText = txt; },
              setSignals: (s) => { signals = { ...signals, ...s }; },
            });
          }
        },
        async fill(value) {
          if (selector === "#username") {
            filledUsername = value;
            if (typeof steps.onFillUsername === "function") {
              steps.onFillUsername({
                setUrl: (u) => { currentUrl = u; },
              });
            }
          }
          if (selector === "#password") filledPassword = value;
        },
      });
      return make();
    },
  };
  const context = {
    async cookies() {
      return currentCookies;
    },
    once() {},
  };
  return {
    context,
    page,
    inspect: () => ({ filledUsername, filledPassword, clickedSelectors }),
  };
}

test("credentials and profile path resolution honor CLI, env, backend dotenv and runtime defaults", () => {
  const args = { cwd: "/tmp/cwd", rootDir: "/tmp/repo" };
  assert.equal(
    resolveCredentialsPath({ ...args, out: "cred.json", envPath: "../env.json", dotenvPath: "../dot.json" }),
    "/tmp/cwd/cred.json",
  );
  assert.equal(
    resolveCredentialsPath({ ...args, envPath: "../.runtime/custom-cred.json", dotenvPath: "../dot.json" }),
    "/tmp/repo/.runtime/custom-cred.json",
  );
  assert.equal(
    resolveCredentialsPath({ ...args, dotenvPath: "../.runtime/dot-cred.json" }),
    "/tmp/repo/.runtime/dot-cred.json",
  );
  assert.equal(resolveCredentialsPath(args), "/tmp/repo/.runtime/zjw-credentials.json");

  assert.equal(resolveProfileDir(args), "/tmp/repo/.runtime/zjw-browser-profile");
  assert.equal(
    resolveProfileDir({ ...args, profile: "my-profile" }),
    "/tmp/cwd/my-profile",
  );
  assert.equal(
    resolveProfileDir({ ...args, dotenvPath: "../.runtime/my-profile" }),
    "/tmp/repo/.runtime/my-profile",
  );
});

test("credentials file enforces 0600 atomic writes, strict reads, and symlink/mode rejection without leaking paths", (t) => {
  const dir = temporaryDir(t);
  const credFile = join(dir, "nested", "zjw-credentials.json");
  const secretUser = "secret-user-sentinel";
  const secretPass = "secret-pass-sentinel";

  writeCredentialsFile(credFile, { username: ` ${secretUser} `, password: secretPass });
  const stats = lstatSync(credFile);
  assert.equal(stats.mode & 0o7777, 0o600);
  assert.deepEqual(readCredentialsFile(credFile), { username: secretUser, password: secretPass });

  chmodSync(credFile, 0o644);
  assert.throws(
    () => readCredentialsFile(credFile),
    (err) => !err.message.includes(dir) && !err.message.includes(secretPass) && err.code !== "ENOENT",
  );

  const linkPath = join(dir, "linked-cred.json");
  symlinkSync(credFile, linkPath);
  assert.throws(() => readCredentialsFile(linkPath), (err) => !err.message.includes(dir));
  assert.throws(
    () => writeCredentialsFile(linkPath, { username: "u", password: "p" }),
    (err) => !err.message.includes(dir),
  );

  assert.throws(
    () => writeCredentialsFile(join(dir, "oversized.json"), { username: "u", password: "x".repeat(5000) }),
    /大小上限/,
  );

  const missingPath = join(dir, "absent", "cred.json");
  assert.throws(() => readCredentialsFile(missingPath), (err) => err.code === "ENOENT");
});

test("ensurePrivateDir creates 0700 directory and rejects symlink components", (t) => {
  const dir = temporaryDir(t);
  const profileDir = join(dir, "profile");
  ensurePrivateDir(profileDir);
  assert.equal(lstatSync(profileDir).isDirectory(), true);
  assert.equal(lstatSync(profileDir).mode & 0o7777, 0o700);

  const linked = join(dir, "linked");
  symlinkSync(profileDir, linked);
  assert.throws(() => ensurePrivateDir(linked), (err) => !err.message.includes(dir));
});

test("probe and obstacle helpers enforce strict auth checks and zero false positives on hidden geetest DOM", () => {
  assert.equal(parseUserProbeBody(VALID_PROBE_BODY), true);
  assert.equal(parseUserProbeBody(VISITOR_PROBE_BODY), false);
  assert.equal(parseUserProbeBody('var isvisitor = false, userinfo = {"UserID": 0};'), false);

  assert.equal(hasLiveUserToken([LIVE_TOKEN_COOKIE], NOW_SEC), true);
  assert.equal(
    hasLiveUserToken([{ ...LIVE_TOKEN_COOKIE, expires: NOW_SEC - 10 }], NOW_SEC),
    false,
  );

  // 隐藏的 .geetest_panel 不会误触发人工干预。
  assert.equal(
    detectLoginObstacle({
      url: "https://sso.zxxk.com/login",
      html: '<div class="geetest_panel" style="display:none">智能验证</div>',
      geetestInteractiveVisible: false,
      geetestPanelVisibleMs: 500,
    }),
    null,
  );
  assert.deepEqual(
    detectLoginObstacle({
      url: "https://sso.zxxk.com/login",
      geetestInteractiveVisible: true,
    }),
    { outcome: "manual_required", reason: "captcha_required" },
  );
  assert.deepEqual(
    detectLoginObstacle({
      url: "https://sso.zxxk.com/login",
      geetestPanelVisibleMs: 4200,
    }),
    { outcome: "manual_required", reason: "captcha_required" },
  );
  assert.deepEqual(
    detectLoginObstacle({
      url: "https://sso.zxxk.com/login",
      errorText: "账号或密码错误",
    }),
    { outcome: "failed", reason: "credentials_invalid" },
  );
});

test("runRenewalFlow restores directly from warm profile without filling credentials", async () => {
  const { context, page, inspect } = createMockHarness({
    initialCookies: [LIVE_TOKEN_COOKIE],
    initialProbeText: VALID_PROBE_BODY,
  });
  const result = await runRenewalFlow({
    context,
    page,
    credentials: { username: "u", password: "p" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.equal(result.outcome, "renewed_from_profile");
  assert.equal(inspect().filledUsername, null);
  assert.equal(inspect().clickedSelectors.length, 0);
});

test("runRenewalFlow restores from SSO auto-redirect when navigating to loginUrl", async () => {
  const { context, page, inspect } = createMockHarness({
    onGoto(url, state) {
      if (url.includes("/login")) {
        state.setUrl("https://zujuan.xkw.com/");
        state.setCookies([LIVE_TOKEN_COOKIE]);
        state.setProbeText(VALID_PROBE_BODY);
      }
    },
  });
  const result = await runRenewalFlow({
    context,
    page,
    credentials: null,
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.equal(result.outcome, "renewed_from_profile");
  assert.equal(inspect().filledUsername, null);
});

test("runRenewalFlow switches to password tab, fills credentials, and writes valid outcome", async () => {
  const { context, page, inspect } = createMockHarness({
    startOnScanTab: true,
    onGoto(url, state) {
      if (url.includes("/login")) {
        state.setUrl("https://sso.zxxk.com/login?service=https%3A%2F%2Fzujuan.xkw.com%2F");
      }
    },
    onSubmit(state) {
      state.setUrl("https://zujuan.xkw.com/");
      state.setCookies([LIVE_TOKEN_COOKIE]);
      state.setProbeText(VALID_PROBE_BODY);
    },
  });
  const result = await runRenewalFlow({
    context,
    page,
    credentials: { username: "teacher1", password: "pw1" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.equal(result.outcome, "renewed_by_password");
  assert.equal(inspect().filledUsername, "teacher1");
  assert.equal(inspect().filledPassword, "pw1");
  assert.deepEqual(inspect().clickedSelectors, ["button.scan-entry-item", "#accountLoginBtn"]);
});

test("runRenewalFlow stops immediately on interactive captcha without retrying", async () => {
  const { context, page } = createMockHarness({
    startOnScanTab: false,
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://sso.zxxk.com/login");
    },
    onSubmit(state) {
      state.setSignals({ geetestInteractiveVisible: true, visibleText: "请拖动滑块完成安全验证" });
    },
  });
  const result = await runRenewalFlow({
    context,
    page,
    credentials: { username: "teacher1", password: "pw1" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(result, { outcome: "manual_required", reason: "captcha_required" });
});

test("runRenewalFlow fails cleanly on prolonged visible geetest loading panel, wrong credentials, or missing credentials", async () => {
  let fakeMs = 0;
  const geetestTimeoutHarness = createMockHarness({
    startOnScanTab: false,
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://sso.zxxk.com/login");
    },
    onSubmit(state) {
      state.setSignals({ geetestPanelVisible: true, geetestInteractiveVisible: false });
    },
  });
  const panelTimeout = await runRenewalFlow({
    context: geetestTimeoutHarness.context,
    page: geetestTimeoutHarness.page,
    credentials: { username: "u", password: "p" },
    timeoutMs: 10_000,
    pollIntervalMs: 1000,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => fakeMs,
    waitFn: async (ms) => { fakeMs += ms; },
  });
  assert.deepEqual(panelTimeout, { outcome: "manual_required", reason: "captcha_required" });

  const invalidHarness = createMockHarness({
    startOnScanTab: false,
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://sso.zxxk.com/login");
    },
    onSubmit(state) {
      state.setSignals({ errorText: "用户名或密码错误" });
    },
  });
  const invalidResult = await runRenewalFlow({
    context: invalidHarness.context,
    page: invalidHarness.page,
    credentials: { username: "u", password: "bad" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(invalidResult, { outcome: "failed", reason: "credentials_invalid" });

  const unconfiguredHarness = createMockHarness({
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://sso.zxxk.com/login");
    },
  });
  const unconfiguredResult = await runRenewalFlow({
    context: unconfiguredHarness.context,
    page: unconfiguredHarness.page,
    credentials: null,
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(unconfiguredResult, { outcome: "failed", reason: "credentials_unconfigured" });
});

test("set-credentials CLI rejects non-interactive execution without leaking paths", (t) => {
  const dir = temporaryDir(t);
  const destination = join(dir, "with-path-sentinel.json");
  const script = fileURLToPath(new URL("./set-credentials.mjs", import.meta.url));
  const child = spawnSync(process.execPath, [script, "--out", destination], {
    input: "user\npass\n",
    encoding: "utf8",
  });
  assert.equal(child.status, 1);
  assert.match(child.stderr, /交互式终端/);
  assert.equal(child.stdout, "");
  assert.equal(child.stderr.includes(dir), false);
  assert.deepEqual(readdirSync(dir), []);
});

test("hasLiveUserToken rejects empty or whitespace token values and probePageSession requires 200 trusted URL", async () => {
  assert.equal(hasLiveUserToken([{ ...LIVE_TOKEN_COOKIE, value: "" }], NOW_SEC), false);
  assert.equal(hasLiveUserToken([{ ...LIVE_TOKEN_COOKIE, value: "   " }], NOW_SEC), false);
  assert.equal(isTrustedUserProbeUrl("https://zujuan.xkw.com/zujuan-api/user"), true);
  assert.equal(isTrustedUserProbeUrl("https://zujuan.xkw.com:8443/zujuan-api/user"), false);
  assert.equal(isTrustedUserProbeUrl("https://user:pass@zujuan.xkw.com/zujuan-api/user"), false);
  assert.equal(isTrustedUserProbeUrl("https://evil.example/zujuan-api/user"), false);
  assert.equal(isTrustedUserProbeUrl("https://zujuan.xkw.com/other"), false);
  assert.equal(isZjwAuthenticatedPageUrl("https://zujuan.xkw.com/"), true);
  assert.equal(isZjwAuthenticatedPageUrl("https://zujuan.xkw.com:8443/"), false);
  assert.equal(isZjwAuthenticatedPageUrl("https://user:pass@zujuan.xkw.com/"), false);

  const non200 = createMockHarness({
    initialCookies: [LIVE_TOKEN_COOKIE],
    initialProbeText: VALID_PROBE_BODY,
    initialProbeStatus: 500,
  });
  assert.equal((await probePageSession(non200.context, non200.page, NOW_SEC)).ok, false);

  const redirectedProbe = createMockHarness({
    initialCookies: [LIVE_TOKEN_COOKIE],
    initialProbeText: VALID_PROBE_BODY,
    initialProbeStatus: 200,
    initialProbeUrl: "https://evil.example/zujuan-api/user",
  });
  assert.equal((await probePageSession(redirectedProbe.context, redirectedProbe.page, NOW_SEC)).ok, false);
});

test("runRenewalFlow verifies trusted HTTPS login origin before filling or submitting credentials", async () => {
  assert.equal(isTrustedCredentialLoginUrl("https://sso.zxxk.com/login?service=x"), true);
  assert.equal(isTrustedCredentialLoginUrl("https://zujuan.xkw.com/login"), true);
  assert.equal(isTrustedCredentialLoginUrl("https://sso.zxxk.com:8443/login"), false);
  assert.equal(isTrustedCredentialLoginUrl("https://zujuan.xkw.com:8443/login"), false);
  assert.equal(isTrustedCredentialLoginUrl("http://sso.zxxk.com/login"), false);
  assert.equal(isTrustedCredentialLoginUrl("https://evil.example/login"), false);
  assert.equal(isTrustedCredentialLoginUrl("https://sso.zxxk.com/other"), false);
  assert.equal(isTrustedCredentialLoginUrl("https://user:pass@sso.zxxk.com/login"), false);

  const evilRedirect = createMockHarness({
    startOnScanTab: false,
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://evil.example/login");
    },
  });
  const blocked = await runRenewalFlow({
    context: evilRedirect.context,
    page: evilRedirect.page,
    credentials: { username: "secret-user", password: "secret-password" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(blocked, { outcome: "failed", reason: "untrusted_login_origin" });
  assert.equal(evilRedirect.inspect().filledUsername, null);
  assert.equal(evilRedirect.inspect().filledPassword, null);
  assert.deepEqual(evilRedirect.inspect().clickedSelectors, []);

  // 即使在填写用户名后中途发生跳转，也必须停止填写密码和提交。
  const midFlowRedirect = createMockHarness({
    startOnScanTab: false,
    onGoto(url, state) {
      if (url.includes("/login")) state.setUrl("https://sso.zxxk.com/login");
    },
    onFillUsername(state) {
      state.setUrl("https://evil.example/login");
    },
  });
  const midBlocked = await runRenewalFlow({
    context: midFlowRedirect.context,
    page: midFlowRedirect.page,
    credentials: { username: "secret-user", password: "secret-password" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(midBlocked, { outcome: "failed", reason: "untrusted_login_origin" });
  assert.equal(midFlowRedirect.inspect().filledPassword, null);
  assert.deepEqual(midFlowRedirect.inspect().clickedSelectors, []);

  // 真实 Playwright routeGuard + elementHandle 上下文绑定：填完用户名后触发主框架跳转时拦截请求且不填密码。
  let activeUrl = "https://sso.zxxk.com/login";
  const mainFrame = {};
  let activeRouteHandler = null;
  let abortedRoute = false;
  let unrouted = false;
  let routeFilledUser = null;
  let routeFilledPass = null;
  let routeSubmitClicked = false;

  const makeHandle = (sel, ownerHrefFn) => ({
    async evaluate(fn) {
      return fn({ ownerDocument: { defaultView: { location: { href: ownerHrefFn() } } } });
    },
    async fill(val) {
      if (sel === "#username") {
        routeFilledUser = val;
        if (activeRouteHandler) {
          await activeRouteHandler({
            request: () => ({
              isNavigationRequest: () => true,
              frame: () => mainFrame,
              url: () => "https://evil.example/phish",
            }),
            abort: async () => { abortedRoute = true; },
            continue: async () => {},
          });
        }
      } else if (sel === "#password") {
        routeFilledPass = val;
      }
    },
    async click() {
      if (sel === "#accountLoginBtn") routeSubmitClicked = true;
    },
    async dispose() {},
  });

  const guardedPage = {
    url: () => activeUrl,
    mainFrame: () => mainFrame,
    async route(_pattern, handler) {
      activeRouteHandler = handler;
    },
    async unroute() {
      unrouted = true;
      activeRouteHandler = null;
    },
    async goto() {
      activeUrl = "https://sso.zxxk.com/login";
    },
    async evaluate() {
      return { ok: true, status: 200, url: "https://zujuan.xkw.com/zujuan-api/user", body: VISITOR_PROBE_BODY };
    },
    async collectRenewalSignals() {
      return { visibleText: "", html: "", geetestPanelVisible: false, geetestInteractiveVisible: false, errorText: "" };
    },
    locator(sel) {
      return {
        first() { return this; },
        async isVisible() {
          return sel === "#username" || sel === "#password" || sel === "#accountLoginBtn";
        },
        async elementHandle() {
          return makeHandle(sel, () => activeUrl);
        },
      };
    },
  };
  const guardedBlocked = await runRenewalFlow({
    context: { async cookies() { return []; }, once() {} },
    page: guardedPage,
    credentials: { username: "secret-user", password: "secret-password" },
    nowSecFn: () => NOW_SEC,
    waitFn: async () => {},
  });
  assert.deepEqual(guardedBlocked, { outcome: "failed", reason: "untrusted_login_origin" });
  assert.equal(routeFilledUser, "secret-user");
  assert.equal(abortedRoute, true);
  assert.equal(unrouted, true);
  assert.equal(routeFilledPass, null);
  assert.equal(routeSubmitClicked, false);
});

test("no-credentials flag explicitly disables fallback loading and rejects conflicting credentials-file", (t) => {
  const dir = temporaryDir(t);
  const credFile = join(dir, "zjw-credentials.json");
  writeCredentialsFile(credFile, { username: "u", password: "p" });

  assert.deepEqual(
    loadRenewalCredentials({
      noCredentials: true,
      envPath: credFile,
      dotenvPath: credFile,
      cwd: dir,
      rootDir: dir,
    }),
    { credentials: null, credentialsUnsafe: false },
  );
  assert.throws(
    () => loadRenewalCredentials({ noCredentials: true, credentialsFile: credFile }),
    /不能同时使用/,
  );

  const script = fileURLToPath(new URL("./renew-cookie.mjs", import.meta.url));
  const conflict = spawnSync(
    process.execPath,
    [script, "--no-credentials", "--credentials-file", credFile, "--json"],
    { encoding: "utf8" },
  );
  assert.equal(conflict.status, 1);
  assert.deepEqual(JSON.parse(conflict.stdout.trim()), { outcome: "failed", reason: "renew_failed" });
  assert.equal(conflict.stdout.includes(dir), false);
});

test("buildPersistentContextOptions provides unified desktop browser fingerprint", () => {
  const headlessOpts = buildPersistentContextOptions();
  assert.equal(headlessOpts.headless, true);
  assert.equal(headlessOpts.acceptDownloads, false);
  assert.deepEqual(headlessOpts.viewport, { width: 1024, height: 700 });
  assert.equal(headlessOpts.viewport, BROWSER_VIEWPORT);
  assert.equal(headlessOpts.deviceScaleFactor, 1);
  assert.equal(headlessOpts.locale, "zh-CN");
  assert.equal(headlessOpts.timezoneId, "Asia/Shanghai");
  assert.match(headlessOpts.userAgent, /Chrome\//);
  assert.equal(headlessOpts.userAgent.includes("HeadlessChrome"), false);

  const headedOpts = buildPersistentContextOptions({ headless: false });
  assert.equal(headedOpts.headless, false);
  assert.equal(headedOpts.userAgent, headlessOpts.userAgent);
});
