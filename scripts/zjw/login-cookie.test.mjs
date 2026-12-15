import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { EventEmitter } from "node:events";
import {
  chmodSync, lstatSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  attachStreamBridge,
  captureCookiesAuto,
  dispatchStreamInput,
  resolveCookiePath,
  runInteractiveLoginFlow,
  selectCookies,
  STREAM_VIEWPORT,
  writeCookieFile,
} from "./login-cookie.mjs";

const NOW_SEC = 1_800_000_000;
const VALID_PROBE_BODY = 'var isvisitor = false, userinfo = {"UserID": 42, "Name": "tester"};';
const VISITOR_PROBE_BODY = "var isvisitor = true, userinfo = {};";
const LIVE_TOKEN_COOKIE = {
  domain: "zujuan.xkw.com",
  name: "user_token",
  value: "live-token-sentinel",
  path: "/",
  expires: NOW_SEC + 3600,
  secure: true,
};

const exampleCookie = {
  domain: "zujuan.xkw.com",
  name: "fake_session",
  value: "test-only=",
  path: "/",
  expires: -1,
  secure: true,
};

function temporaryDir(t) {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), "mathagent-zjw-test-")));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("output resolution honors CLI, process environment, backend dotenv and the repository default", () => {
  const args = {
    cwd: resolve("invocation"),
    rootDir: resolve("repository"),
    out: "chosen.json",
    envPath: "../env.json",
    dotenvPath: "../dot.json",
  };
  assert.equal(resolveCookiePath(args), join(args.cwd, "chosen.json"));
  assert.equal(resolveCookiePath({ ...args, out: undefined }), join(args.rootDir, "env.json"));
  assert.equal(
    resolveCookiePath({ ...args, out: undefined, envPath: " " }),
    join(args.rootDir, "dot.json"),
  );
  assert.equal(
    resolveCookiePath({ cwd: args.cwd, rootDir: args.rootDir }),
    join(args.rootDir, ".runtime", "zjw-cookie.json"),
  );
});

test("only the two exact domains and supported cookie fields are exported", () => {
  const answerImage = {
    ...exampleCookie, domain: ".IMZUJUAN.XKW.COM", path: "/answers", expires: 1_900_000_000,
  };
  assert.deepEqual(
    selectCookies([
      { ...exampleCookie, httpOnly: true, unrelated: "discard" },
      answerImage,
      { ...exampleCookie, domain: ".xkw.com" },
      { ...exampleCookie, domain: "sub.zujuan.xkw.com" },
      { ...exampleCookie, domain: "zujuan.xkw.com.example.test" },
    ]),
    [exampleCookie, { ...answerImage, domain: "imzujuan.xkw.com" }],
  );
});

test("cookie text rejects separators and control characters anywhere in name, value and path", () => {
  assert.deepEqual(selectCookies([
    { ...exampleCookie, name: "bad=name" },
    { ...exampleCookie, name: "bad\n" },
    { ...exampleCookie, value: "bad;value" },
    { ...exampleCookie, value: "bad\r\n" },
    { ...exampleCookie, path: "/bad\n" },
    { ...exampleCookie, path: "no-slash" },
    { ...exampleCookie, secure: 1 },
    { ...exampleCookie, expires: Infinity },
  ]), []);
});

test("write creates a private file and replaces the directory entry atomically", (t) => {
  const dir = temporaryDir(t);
  const destination = join(dir, "nested", "session.json");
  const first = { cookies: [exampleCookie] };
  writeCookieFile(destination, first);
  assert.deepEqual(JSON.parse(readFileSync(destination, "utf8")), first);
  const before = lstatSync(destination);
  assert.equal(before.mode & 0o7777, 0o600);

  const next = { cookies: [{ ...exampleCookie, value: "updated-test-value" }] };
  writeCookieFile(destination, next);
  const after = lstatSync(destination);
  assert.notEqual(after.ino, before.ino);
  assert.equal(after.mode & 0o7777, 0o600);
  assert.deepEqual(JSON.parse(readFileSync(destination, "utf8")), next);
  assert.deepEqual(readdirSync(join(dir, "nested")).sort(), ["session.json", "session.json.lock"]);
  assert.equal(lstatSync(destination + ".lock").mode & 0o7777, 0o600);
});

test("destination, parent and lock symlinks cannot redirect the write", (t) => {
  const dir = temporaryDir(t);
  const untouched = join(dir, "untouched.json");
  const dest = join(dir, "session.json");
  const parentLink = join(dir, "linked-parent");
  writeFileSync(untouched, "sentinel", { mode: 0o600 });
  symlinkSync(untouched, dest);
  symlinkSync(dir, parentLink);
  symlinkSync(untouched, join(dir, "other.json.lock"));

  for (const target of [dest, join(parentLink, "absent.json"), join(dir, "other.json")]) {
    assert.throws(() => writeCookieFile(target, { cookies: [exampleCookie] }), /无法安全保存/);
  }
  assert.equal(lstatSync(dest).isSymbolicLink(), true);
  assert.equal(readFileSync(untouched, "utf8"), "sentinel");
  assert.deepEqual(readdirSync(dir).sort(), [
    "linked-parent", "other.json.lock", "session.json", "untouched.json",
  ]);
});

test("an oversized export and an insecure lock leave the previous cookie file intact", (t) => {
  const dir = temporaryDir(t);
  const dest = join(dir, "session.json");
  writeCookieFile(dest, { cookies: [exampleCookie] });
  const before = readFileSync(dest);
  assert.throws(
    () => writeCookieFile(dest, { cookies: [{ ...exampleCookie, value: "x".repeat(65_536) }] }),
    /大小上限/,
  );
  chmodSync(dest + ".lock", 0o644);
  assert.throws(() => writeCookieFile(dest, { cookies: [exampleCookie] }), /无法安全保存/);
  assert.deepEqual(readFileSync(dest), before);
});

test("CLI rejects a non-interactive export without printing arbitrary arguments or the output path", (t) => {
  const dir = temporaryDir(t);
  const destination = join(dir, "with-path-sentinel.json");
  const script = fileURLToPath(new URL("./login-cookie.mjs", import.meta.url));
  const child = spawnSync(process.execPath, [script, "--out", destination], {
    input: "y\n",
    encoding: "utf8",
  });
  assert.equal(child.status, 1);
  assert.match(child.stderr, /交互式终端/);
  assert.equal(child.stdout, "");
  assert.equal(child.stderr.includes(dir), false);
  assert.deepEqual(readdirSync(dir), []);
});

function createInteractiveMock({
  initialCookies = [],
  initialProbeBody = VISITOR_PROBE_BODY,
  initialProbeStatus = 200,
  initialProbeUrl = "https://zujuan.xkw.com/zujuan-api/user",
  onGoto,
  onWait,
} = {}) {
  let currentUrl = "about:blank";
  let currentCookies = initialCookies;
  let probeBody = initialProbeBody;
  let probeStatus = initialProbeStatus;
  let probeUrl = initialProbeUrl;
  let openPages = [];
  let closeHandler = null;
  let waitCount = 0;

  const page = {
    url: () => currentUrl,
    async goto(url) {
      currentUrl = url;
      if (typeof onGoto === "function") {
        await onGoto(url, {
          setUrl: (u) => { currentUrl = u; },
          setCookies: (c) => { currentCookies = c; },
          setProbeBody: (b) => { probeBody = b; },
          setProbeStatus: (s) => { probeStatus = s; },
          setProbeUrl: (u) => { probeUrl = u; },
          closeContext: () => { openPages = []; closeHandler?.(); },
        });
      }
    },
    async evaluate() {
      return {
        ok: probeStatus >= 200 && probeStatus < 300,
        status: probeStatus,
        url: probeUrl,
        body: probeStatus >= 200 && probeStatus < 300 ? probeBody : "",
      };
    },
  };
  openPages = [page];

  const context = {
    pages: () => openPages,
    async cookies() {
      return currentCookies;
    },
    once(event, handler) {
      if (event === "close") closeHandler = handler;
    },
  };

  return {
    context,
    page,
    waitFn: async (ms, signal) => {
      waitCount += 1;
      if (signal?.aborted) return;
      if (typeof onWait === "function") {
        await onWait(waitCount, ms, {
          setUrl: (u) => { currentUrl = u; },
          setCookies: (c) => { currentCookies = c; },
          setProbeBody: (b) => { probeBody = b; },
          setProbeStatus: (s) => { probeStatus = s; },
          setProbeUrl: (u) => { probeUrl = u; },
          closeContext: () => { openPages = []; closeHandler?.(); },
        });
      }
    },
  };
}

test("runInteractiveLoginFlow polls past SSO/visitor states and resolves with filtered cookies once UserID > 0 and user_token are live", async () => {
  let fakeMs = 0;
  let evaluatedOnSso = false;
  const mock = createInteractiveMock({
    onGoto: (_url, state) => {
      state.setUrl("https://sso.zxxk.com/login?service=https%3A%2F%2Fzujuan.xkw.com%2F");
    },
    onWait: (step, ms, state) => {
      fakeMs += ms;
      if (step === 1) {
        // 跳转到 signin-cas 或未登录首页时不应提前判定成功。
        state.setUrl("https://zujuan.xkw.com/signin-cas?ticket=abc");
        state.setCookies([LIVE_TOKEN_COOKIE]);
        state.setProbeBody(VALID_PROBE_BODY);
      } else if (step === 2) {
        // 即使回到主站，如果 userinfo 仍是游客或 UserID=0 也不算成功。
        state.setUrl("https://zujuan.xkw.com/");
        state.setCookies([{ ...LIVE_TOKEN_COOKIE, expires: NOW_SEC - 10 }]);
        state.setProbeBody('var isvisitor = false, userinfo = {"UserID": 0};');
      } else if (step === 3) {
        state.setCookies([
          LIVE_TOKEN_COOKIE,
          { domain: ".imzujuan.xkw.com", name: "img", value: "ok", path: "/", expires: -1, secure: true },
          { domain: ".xkw.com", name: "ignored", value: "nope", path: "/", expires: -1, secure: true },
        ]);
        state.setProbeBody(VALID_PROBE_BODY);
      }
    },
  });
  const origEval = mock.page.evaluate;
  mock.page.evaluate = async () => {
    if (mock.page.url().includes("sso.zxxk.com")) evaluatedOnSso = true;
    return await origEval();
  };

  const result = await runInteractiveLoginFlow({
    context: mock.context,
    page: mock.page,
    timeoutMs: 10_000,
    pollIntervalMs: 500,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => fakeMs,
    waitFn: mock.waitFn,
  });

  assert.equal(evaluatedOnSso, false);
  assert.equal(result.outcome, "authenticated");
  assert.equal(result.reason, null);
  assert.deepEqual(result.cookies, [
    LIVE_TOKEN_COOKIE,
    { domain: "imzujuan.xkw.com", name: "img", value: "ok", path: "/", expires: -1, secure: true },
  ]);
});

test("runInteractiveLoginFlow returns cancelled when user closes the browser window", async () => {
  let fakeMs = 0;
  const mock = createInteractiveMock({
    onGoto: (_url, state) => {
      state.setUrl("https://sso.zxxk.com/login");
    },
    onWait: (step, ms, state) => {
      fakeMs += ms;
      if (step === 1) state.closeContext();
    },
  });

  const result = await runInteractiveLoginFlow({
    context: mock.context,
    page: mock.page,
    timeoutMs: 10_000,
    pollIntervalMs: 500,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => fakeMs,
    waitFn: mock.waitFn,
  });
  assert.deepEqual(result, { outcome: "cancelled", reason: "window_closed" });

  const closedDuringGoto = createInteractiveMock({
    onGoto: (_url, state) => {
      state.closeContext();
      throw new Error("Target page, context or browser has been closed");
    },
  });
  const gotoResult = await runInteractiveLoginFlow({
    context: closedDuringGoto.context,
    page: closedDuringGoto.page,
    timeoutMs: 10_000,
    pollIntervalMs: 500,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => 0,
    waitFn: closedDuringGoto.waitFn,
  });
  assert.deepEqual(gotoResult, { outcome: "cancelled", reason: "window_closed" });
});

test("runInteractiveLoginFlow returns timeout when deadline expires without authentication", async () => {
  let fakeMs = 0;
  const mock = createInteractiveMock({
    onGoto: (_url, state) => {
      state.setUrl("https://sso.zxxk.com/login");
    },
    onWait: (_step, ms) => {
      fakeMs += ms;
    },
  });

  const result = await runInteractiveLoginFlow({
    context: mock.context,
    page: mock.page,
    timeoutMs: 1500,
    pollIntervalMs: 500,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => fakeMs,
    waitFn: mock.waitFn,
  });
  assert.deepEqual(result, { outcome: "timeout", reason: "login_timeout" });
});

test("runInteractiveLoginFlow rejects empty user_token and non-200 probe responses", async () => {
  let fakeMs = 0;
  const mock = createInteractiveMock({
    onGoto: (_url, state) => {
      state.setUrl("https://zujuan.xkw.com/");
      state.setCookies([{ ...LIVE_TOKEN_COOKIE, value: "" }]);
      state.setProbeBody(VALID_PROBE_BODY);
    },
    onWait: (step, ms, state) => {
      fakeMs += ms;
      if (step === 1) {
        state.setCookies([LIVE_TOKEN_COOKIE]);
        state.setProbeStatus(401);
      } else if (step === 2) {
        state.setProbeStatus(200);
        state.setProbeUrl("https://evil.example/zujuan-api/user");
      }
    },
  });

  const result = await runInteractiveLoginFlow({
    context: mock.context,
    page: mock.page,
    timeoutMs: 1200,
    pollIntervalMs: 500,
    nowSecFn: () => NOW_SEC,
    nowMsFn: () => fakeMs,
    waitFn: mock.waitFn,
  });
  assert.deepEqual(result, { outcome: "timeout", reason: "login_timeout" });
});

test("auto JSON CLI rejects invalid timeout-ms without leaking paths", (t) => {
  const dir = temporaryDir(t);
  const destination = join(dir, "with-path-sentinel.json");
  const script = fileURLToPath(new URL("./login-cookie.mjs", import.meta.url));
  const child = spawnSync(
    process.execPath,
    [script, "--auto", "--json", "--out", destination, "--timeout-ms", "100"],
    { encoding: "utf8" },
  );
  assert.equal(child.status, 1);
  assert.deepEqual(JSON.parse(child.stdout.trim()), { outcome: "failed", reason: "login_failed" });
  assert.equal(child.stdout.includes(dir), false);
  assert.equal(child.stderr.includes(dir), false);
});

test("runInteractiveLoginFlow respects pre-aborted signals, abort during valid probe return, and hanging probes", async () => {
  // 1. 启动前 signal 已中止：不得发起 page.goto()。
  let gotoCalls = 0;
  const preAbortController = new AbortController();
  preAbortController.abort();
  const preMock = createInteractiveMock({
    onGoto() {
      gotoCalls += 1;
    },
  });
  const preResult = await runInteractiveLoginFlow({
    context: preMock.context,
    page: preMock.page,
    signal: preAbortController.signal,
    timeoutMs: 5000,
    pollIntervalMs: 100,
  });
  assert.deepEqual(preResult, { outcome: "cancelled", reason: "window_closed" });
  assert.equal(gotoCalls, 0);

  // 2. 探针执行期间收到中止信号，即便探针返回有效结果也必须返回 cancelled。
  const duringAbort = new AbortController();
  const duringMock = createInteractiveMock({
    onGoto(_url, state) {
      state.setUrl("https://zujuan.xkw.com/");
      state.setCookies([LIVE_TOKEN_COOKIE]);
      state.setProbeBody(VALID_PROBE_BODY);
    },
  });
  const baseEval = duringMock.page.evaluate;
  duringMock.page.evaluate = async () => {
    duringAbort.abort();
    return await baseEval();
  };
  const duringResult = await runInteractiveLoginFlow({
    context: duringMock.context,
    page: duringMock.page,
    signal: duringAbort.signal,
    timeoutMs: 5000,
    pollIntervalMs: 100,
    nowSecFn: () => NOW_SEC,
  });
  assert.deepEqual(duringResult, { outcome: "cancelled", reason: "window_closed" });

  // 3. 探针挂起不返回时收到中止信号，必须立即中断等待并退出为 cancelled。
  const hangAbort = new AbortController();
  const hangMock = createInteractiveMock({
    onGoto(_url, state) {
      state.setUrl("https://zujuan.xkw.com/");
      state.setCookies([LIVE_TOKEN_COOKIE]);
    },
  });
  hangMock.page.evaluate = () => new Promise(() => {});
  setTimeout(() => hangAbort.abort(), 20);
  const hangResult = await runInteractiveLoginFlow({
    context: hangMock.context,
    page: hangMock.page,
    signal: hangAbort.signal,
    timeoutMs: 5000,
    pollIntervalMs: 100,
    nowSecFn: () => NOW_SEC,
  });
  assert.deepEqual(hangResult, { outcome: "cancelled", reason: "window_closed" });
});

test("captureCookiesAuto aborts cookie write and cleans up listeners if stdin EOF or SIGTERM arrives during context.close()", async () => {
  for (const trigger of ["stdin_end", "sigterm"]) {
    const fakeProcess = new EventEmitter();
    fakeProcess.env = {};
    const fakeStdin = new EventEmitter();
    fakeStdin.readableEnded = false;
    fakeStdin.destroyed = false;
    fakeStdin.resume = () => {};
    fakeStdin.pause = () => {};

    let writeCount = 0;
    const outcome = await captureCookiesAuto("/tmp/unused-profile", "/tmp/unused-cookie.json", 5000, {
      watchStdin: true,
      processObj: fakeProcess,
      stdinStream: fakeStdin,
      ensureDirFn: () => {},
      launchContextFn: async () => ({
        pages: () => [{}],
        close: async () => {
          if (trigger === "stdin_end") {
            fakeStdin.readableEnded = true;
            fakeStdin.emit("end");
          } else {
            fakeProcess.emit("SIGTERM");
          }
        },
      }),
      runFlowFn: async () => ({ outcome: "authenticated", reason: null, cookies: [LIVE_TOKEN_COOKIE] }),
      writeCookieFn: () => {
        writeCount += 1;
      },
    });

    assert.deepEqual(outcome, { outcome: "cancelled", reason: "window_closed" });
    assert.equal(writeCount, 0);
    assert.equal(fakeProcess.listenerCount("SIGTERM"), 0);
    assert.equal(fakeProcess.listenerCount("SIGINT"), 0);
    assert.equal(fakeStdin.listenerCount("end"), 0);
    assert.equal(fakeStdin.listenerCount("close"), 0);
  }
});

test("captureCookiesAuto refuses cookie write on context.close() timeout or failure, and handles pre-timeout stdin EOF", async () => {
  const createDeps = (closeImpl) => {
    const fakeProcess = new EventEmitter();
    fakeProcess.env = {};
    const fakeStdin = new EventEmitter();
    fakeStdin.readableEnded = false;
    fakeStdin.destroyed = false;
    fakeStdin.resume = () => {};
    fakeStdin.pause = () => {};
    let writeCount = 0;
    return {
      fakeProcess,
      fakeStdin,
      getWriteCount: () => writeCount,
      opts: {
        watchStdin: true,
        processObj: fakeProcess,
        stdinStream: fakeStdin,
        ensureDirFn: () => {},
        closeTimeoutMs: 40,
        launchContextFn: async () => ({
          pages: () => [{}],
          close: closeImpl,
        }),
        runFlowFn: async () => ({ outcome: "authenticated", reason: null, cookies: [LIVE_TOKEN_COOKIE] }),
        writeCookieFn: () => {
          writeCount += 1;
        },
      },
    };
  };

  // 1. context.close() 超时：绝不写入 Cookie。
  const timeoutCase = createDeps(() => new Promise(() => {}));
  const timeoutOutcome = await captureCookiesAuto("/tmp/unused-profile", "/tmp/unused-cookie.json", 5000, timeoutCase.opts);
  assert.deepEqual(timeoutOutcome, { outcome: "failed", reason: "login_failed" });
  assert.equal(timeoutCase.getWriteCount(), 0);
  assert.equal(timeoutCase.fakeProcess.listenerCount("SIGTERM"), 0);
  assert.equal(timeoutCase.fakeStdin.listenerCount("end"), 0);

  // 2. context.close() 异常拒绝：绝不写入 Cookie。
  const rejectCase = createDeps(async () => {
    throw new Error("close failed");
  });
  const rejectOutcome = await captureCookiesAuto("/tmp/unused-profile", "/tmp/unused-cookie.json", 5000, rejectCase.opts);
  assert.deepEqual(rejectOutcome, { outcome: "failed", reason: "login_failed" });
  assert.equal(rejectCase.getWriteCount(), 0);
  assert.equal(rejectCase.fakeProcess.listenerCount("SIGINT"), 0);
  assert.equal(rejectCase.fakeStdin.listenerCount("close"), 0);

  // 3. context.close() 挂起且在超时前收到 stdin EOF：返回 cancelled，且绝不写入 Cookie。
  const eofDuringHang = createDeps(() => {
    setTimeout(() => {
      eofDuringHang.fakeStdin.readableEnded = true;
      eofDuringHang.fakeStdin.emit("end");
    }, 10);
    return new Promise(() => {});
  });
  const eofOutcome = await captureCookiesAuto("/tmp/unused-profile", "/tmp/unused-cookie.json", 5000, eofDuringHang.opts);
  assert.deepEqual(eofOutcome, { outcome: "cancelled", reason: "window_closed" });
  assert.equal(eofDuringHang.getWriteCount(), 0);
  assert.equal(eofDuringHang.fakeProcess.listenerCount("SIGTERM"), 0);
  assert.equal(eofDuringHang.fakeStdin.listenerCount("end"), 0);
});

test("dispatchStreamInput clamps coordinates and enforces key/text allowlists", async () => {
  const ops = [];
  const mockPage = {
    mouse: {
      async move(x, y) { ops.push(["move", x, y]); },
      async down(opt) { ops.push(["down", opt.button]); },
      async up(opt) { ops.push(["up", opt.button]); },
      async wheel(dx, dy) { ops.push(["wheel", dx, dy]); },
    },
    keyboard: {
      async press(key) { ops.push(["press", key]); },
      async insertText(text) { ops.push(["text", text]); },
    },
    async reload(opt) { ops.push(["reload", opt.waitUntil]); },
  };

  assert.equal(await dispatchStreamInput(mockPage, { type: "mouse_down", x: -10, y: 9999, button: "evil" }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "mouse_move", x: 300.4, y: 200.6 }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "mouse_up", x: 300, y: 200, button: "right" }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "wheel", x: 100, y: 120, delta_x: 5000, delta_y: -120 }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "key_press", key: "Enter" }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "key_press", key: "F12" }), false);
  assert.equal(await dispatchStreamInput(mockPage, { type: "insert_text", text: "13800138000" }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "insert_text", text: "bad\ntext" }), false);
  assert.equal(await dispatchStreamInput(mockPage, { type: "select_all" }), true);
  assert.equal(await dispatchStreamInput(mockPage, { type: "reload" }), true);

  assert.deepEqual(ops, [
    ["move", 0, STREAM_VIEWPORT.height],
    ["down", "left"],
    ["move", 300, 201],
    ["move", 300, 200],
    ["up", "right"],
    ["move", 100, 120],
    ["wheel", 2000, -120],
    ["press", "Enter"],
    ["text", "13800138000"],
    ["press", process.platform === "darwin" ? "Meta+a" : "Control+a"],
    ["reload", "domcontentloaded"],
  ]);
});

test("attachStreamBridge streams frames with ack, handles popup pages, routes cancel, and pairs with captureCookiesAuto", async () => {
  const emitted = [];
  const acks = [];
  const fakeStdin = new EventEmitter();
  const fakeContext = new EventEmitter();
  const cdpSessions = [];
  fakeContext.newCDPSession = async () => {
    const sess = new EventEmitter();
    sess.send = async (method, params) => {
      if (method === "Page.screencastFrameAck") acks.push(params.sessionId);
    };
    sess.detach = async () => {};
    cdpSessions.push(sess);
    return sess;
  };
  const dispatched = [];
  let cancelled = false;
  const page1 = { async screenshot() { return Buffer.from([0xff, 0xd8, 0x01]); } };
  const page2 = { async screenshot() { return Buffer.from([0xff, 0xd8, 0x02]); } };

  const bridge = await attachStreamBridge({
    context: fakeContext,
    page: page1,
    stdinStream: fakeStdin,
    emitLine: (obj) => emitted.push(obj),
    onCancel: () => { cancelled = true; },
    initialFallbackMs: 25,
    dispatchFn: async (targetPage, cmd) => {
      dispatched.push({ targetPage, cmd });
    },
  });

  // 1. 收到 CDP 帧立即 ack 并推流。
  cdpSessions[0].emit("Page.screencastFrame", { sessionId: 7, data: "Zmlyc3Q=" });
  await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(acks, [7]);
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0].type, "frame");
  assert.equal(emitted[0].seq, 1);
  assert.equal(emitted[0].data, "Zmlyc3Q=");

  // 2. 新弹窗页面打开后切换输入与推流目标。
  fakeContext.emit("page", page2);
  await new Promise((r) => setTimeout(r, 20));
  fakeStdin.emit("data", Buffer.from(`${JSON.stringify({ type: "mouse_down", x: 10, y: 20 })}\n`));
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].targetPage, page2);

  // 3. cancel 指令即时生效。
  fakeStdin.emit("data", '{"type":"cancel"}\n');
  assert.equal(cancelled, true);

  await bridge.dispose();
  assert.equal(fakeStdin.listenerCount("data"), 0);

  // 4. captureCookiesAuto stream=true 正常清理并写入 Cookie。
  const streamFakeProcess = new EventEmitter();
  streamFakeProcess.env = {};
  const streamFakeStdin = new EventEmitter();
  streamFakeStdin.readableEnded = false;
  streamFakeStdin.destroyed = false;
  streamFakeStdin.resume = () => {};
  streamFakeStdin.pause = () => {};
  let disposedBridge = false;
  let savedCookies = null;
  const streamRes = await captureCookiesAuto("/tmp/unused-profile", "/tmp/unused-cookie.json", 5000, {
    watchStdin: true,
    stream: true,
    processObj: streamFakeProcess,
    stdinStream: streamFakeStdin,
    ensureDirFn: () => {},
    launchContextFn: async () => ({
      pages: () => [page1],
      async close() {},
    }),
    attachBridgeFn: async () => ({
      async dispose() {
        disposedBridge = true;
      },
    }),
    runFlowFn: async () => ({ outcome: "authenticated", reason: null, cookies: [LIVE_TOKEN_COOKIE] }),
    writeCookieFn: (_target, payload) => {
      savedCookies = payload;
    },
  });
  assert.deepEqual(streamRes, { outcome: "authenticated", reason: null });
  assert.equal(disposedBridge, true);
  assert.deepEqual(savedCookies, { cookies: [LIVE_TOKEN_COOKIE] });
});
