import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import {
  closeSync, constants, fchmodSync, fstatSync, fsyncSync, lstatSync, mkdirSync, openSync, readFileSync,
  renameSync, statSync, unlinkSync, writeFileSync,
} from "node:fs";
import { basename, dirname, parse, relative, resolve, sep } from "node:path";
import { createInterface } from "node:readline/promises";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs, parseEnv } from "node:util";

const ROOT_DIR = fileURLToPath(new URL("../../", import.meta.url));
const PAGE_HOST = "zujuan.xkw.com";
const ALLOWED_COOKIE_HOSTS = new Set([PAGE_HOST, "imzujuan.xkw.com"]);
const MAX_COOKIE_BYTES = 64 * 1024;
const LOCK_WAIT_SECONDS = 12;
const COOKIE_NAME = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const COOKIE_VALUE = /^[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*$/;
const COOKIE_PATH = /^\/[^;\x00-\x1f\x7f]*$/;

class LoginCookieError extends Error {}

export function resolveCookiePath({ out, envPath, dotenvPath, cwd, rootDir }) {
  if (out) return resolve(cwd, out);
  const configured = envPath?.trim() || dotenvPath?.trim();
  return configured
    ? resolve(rootDir, "backend", configured)
    : resolve(rootDir, ".runtime", "zjw-cookie.json");
}

export function selectCookies(cookies) {
  const selected = [];
  for (const cookie of cookies) {
    const { domain: cookieDomain, name, value, path, expires, secure } = cookie ?? {};
    if (typeof cookieDomain !== "string") continue;
    const domain = cookieDomain.toLowerCase().replace(/^\./, "");
    if (!ALLOWED_COOKIE_HOSTS.has(domain)) continue;
    if (typeof name !== "string" || !COOKIE_NAME.test(name)) continue;
    if (typeof value !== "string" || !COOKIE_VALUE.test(value)) continue;
    if (typeof path !== "string" || !COOKIE_PATH.test(path)) continue;
    if (!Number.isFinite(expires) || typeof secure !== "boolean") continue;
    selected.push({ domain, name, value, path, expires, secure });
  }
  return selected;
}

function enterOutputDirectory(directory) {
  const { root } = parse(directory);
  process.chdir(root);
  const components = relative(root, directory).split(sep).filter(Boolean);
  for (const component of components) {
    try {
      mkdirSync(component, { mode: 0o700 });
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
    }
    const entry = lstatSync(component);
    if (!entry.isDirectory()) throw new Error();
    process.chdir(component);
    const opened = statSync(".");
    if (entry.dev !== opened.dev || entry.ino !== opened.ino) throw new Error();
  }
}

function checkOutputFile(name) {
  const entry = lstatSync(name, { throwIfNoEntry: false });
  if (entry && !entry.isFile()) throw new Error();
}

function acquireCookieLock(name) {
  const wait = String(LOCK_WAIT_SECONDS);
  let command;
  let args;
  if (process.platform === "darwin") {
    command = "/usr/bin/lockf";
    args = ["-s", "-t", wait, "3"];
  } else if (process.platform === "linux") {
    command = "/usr/bin/flock";
    args = ["-w", wait, "-E", "75", "3"];
  } else {
    throw new LoginCookieError("当前系统无法获取组卷网登录态文件锁。");
  }

  const lockName = `${name}.lock`;
  const flags = constants.O_RDWR | constants.O_CREAT | constants.O_NOFOLLOW | constants.O_NONBLOCK;
  const fd = openSync(lockName, flags, 0o600);
  try {
    const info = fstatSync(fd);
    if (!info.isFile() || (info.mode & 0o7777) !== 0o600) throw new Error();
    // 子进程在继承的 fd 上取得 flock，父进程持有同一锁直到关闭 fd。
    const result = spawnSync(command, args, {
      stdio: ["ignore", "ignore", "ignore", fd],
      timeout: (LOCK_WAIT_SECONDS + 1) * 1000,
    });
    if (result.status === 75) throw new LoginCookieError("组卷网巡检正在使用登录态，请稍后重试保存。");
    if (result.status !== 0) throw new LoginCookieError("无法获取组卷网登录态文件锁。");
    const entry = lstatSync(lockName);
    if (entry.dev !== info.dev || entry.ino !== info.ino || (entry.mode & 0o7777) !== 0o600) throw new Error();
    return fd;
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

export function writeCookieFile(file, payload) {
  const body = `${JSON.stringify(payload)}\n`;
  if (Buffer.byteLength(body) > MAX_COOKIE_BYTES) {
    throw new LoginCookieError("组卷网登录态数据超过本地文件大小上限。");
  }
  const originalDirectory = process.cwd();
  const target = resolve(file);
  const name = basename(target);
  const tempName = `.zjw-cookie-${randomUUID()}.tmp`;
  let created = false;
  let lock;
  try {
    // Node 没有 openat。逐级核对并固定当前目录后，用相对路径完成整个同步写入。
    enterOutputDirectory(dirname(target));
    checkOutputFile(name);
    lock = acquireCookieLock(name);
    const flags = constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW;
    const fd = openSync(tempName, flags, 0o600);
    created = true;
    try {
      writeFileSync(fd, body, "utf8");
      fchmodSync(fd, 0o600);
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    checkOutputFile(name);
    renameSync(tempName, name);
    created = false;
  } catch (error) {
    if (error instanceof LoginCookieError) throw error;
    throw new LoginCookieError("无法安全保存组卷网登录态。请确认输出目录可写，且目录与目标文件均使用真实路径。");
  } finally {
    if (created) {
      try { unlinkSync(tempName); } catch { /* 保留原始的安全错误提示。 */ }
    }
    if (lock !== undefined) closeSync(lock);
    process.chdir(originalDirectory);
  }
}

function readBackendEnv() {
  try {
    return parseEnv(readFileSync(resolve(ROOT_DIR, "backend", ".env"), "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return {};
    throw new LoginCookieError("无法读取 backend/.env 中的组卷网配置。");
  }
}

async function captureCookies() {
  // 避免 Playwright 协议调试输出和 Selenium 远程启动覆盖本机交互。
  for (const key of ["DEBUG", "DEBUG_FILE", "PWDEBUG", "SELENIUM_REMOTE_URL"]) delete process.env[key];
  let browser;
  try {
    const { chromium } = await import("playwright");
    browser = await chromium.launch({ headless: false });
    const context = await browser.newContext({ acceptDownloads: false });
    const page = await context.newPage();
    await page.goto(`https://${PAGE_HOST}/`, { waitUntil: "domcontentloaded", timeout: 30_000 });
    const input = createInterface({ input: process.stdin, output: process.stdout });
    const abort = new AbortController();
    browser.once("disconnected", () => abort.abort());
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
    if (browser) await browser.close().catch(() => {});
  }
}

async function main() {
  let args;
  try {
    args = parseArgs({ options: { out: { type: "string" }, help: { type: "boolean", short: "h" } } }).values;
    if (args.out !== undefined && !args.out.trim()) throw new Error();
  } catch {
    throw new LoginCookieError("用法：node scripts/zjw/login-cookie.mjs [--out <path>]");
  }
  if (args.help) {
    console.log("用法：node scripts/zjw/login-cookie.mjs [--out <path>]");
    return;
  }
  if (!process.stdin.isTTY) throw new LoginCookieError("请在交互式终端运行组卷网续登脚本。");

  const config = readBackendEnv();
  const target = resolveCookiePath({
    out: args.out,
    envPath: process.env.ZJW_COOKIE_FILE,
    dotenvPath: config.ZJW_COOKIE_FILE,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });
  const cookies = await captureCookies();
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
    console.error(error instanceof LoginCookieError ? error.message : "组卷网续登脚本执行失败。");
    process.exitCode = 1;
  });
}
