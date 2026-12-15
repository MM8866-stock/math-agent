import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import {
  chmodSync, closeSync, constants, fchmodSync, fstatSync, fsyncSync, lstatSync, mkdirSync,
  openSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync,
} from "node:fs";
import { basename, dirname, parse, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parseEnv } from "node:util";

export const ROOT_DIR = fileURLToPath(new URL("../../", import.meta.url));
export const PAGE_HOST = "zujuan.xkw.com";
export const ALLOWED_COOKIE_HOSTS = new Set([PAGE_HOST, "imzujuan.xkw.com"]);
export const MAX_COOKIE_BYTES = 64 * 1024;
export const MAX_CREDENTIALS_BYTES = 4 * 1024;

const LOCK_WAIT_SECONDS = 12;
const COOKIE_NAME = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/;
const COOKIE_VALUE = /^[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*$/;
const COOKIE_PATH = /^\/[^;\x00-\x1f\x7f]*$/;
const CONTROL_CHARS = /[\x00-\x1f\x7f]/;

export class LoginCookieError extends Error {}

function missingPrivateError(message) {
  return Object.assign(new LoginCookieError(message), { code: "ENOENT" });
}

export function resolveCookiePath({ out, envPath, dotenvPath, cwd, rootDir = ROOT_DIR }) {
  if (out) return resolve(cwd, out);
  const configured = envPath?.trim() || dotenvPath?.trim();
  return configured
    ? resolve(rootDir, "backend", configured)
    : resolve(rootDir, ".runtime", "zjw-cookie.json");
}

export function resolveCredentialsPath({ out, envPath, dotenvPath, cwd, rootDir = ROOT_DIR }) {
  if (out) return resolve(cwd, out);
  const configured = envPath?.trim() || dotenvPath?.trim();
  return configured
    ? resolve(rootDir, "backend", configured)
    : resolve(rootDir, ".runtime", "zjw-credentials.json");
}

export function resolveProfileDir({ profile, envPath, dotenvPath, cwd, rootDir = ROOT_DIR }) {
  if (profile) return resolve(cwd, profile);
  const configured = envPath?.trim() || dotenvPath?.trim();
  return configured
    ? resolve(rootDir, "backend", configured)
    : resolve(rootDir, ".runtime", "zjw-browser-profile");
}

export function readBackendEnv(rootDir = ROOT_DIR) {
  try {
    return parseEnv(readFileSync(resolve(rootDir, "backend", ".env"), "utf8"));
  } catch (error) {
    if (error.code === "ENOENT") return {};
    throw new LoginCookieError("无法读取 backend/.env 中的组卷网配置。");
  }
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

function walkDirectory(directory, { create = true } = {}) {
  const target = resolve(directory);
  const { root } = parse(target);
  process.chdir(root);
  const components = relative(root, target).split(sep).filter(Boolean);
  for (const component of components) {
    if (create) {
      try {
        mkdirSync(component, { mode: 0o700 });
      } catch (error) {
        if (error.code !== "EEXIST") throw error;
      }
    }
    const entry = lstatSync(component, { throwIfNoEntry: false });
    if (!entry) {
      const missing = new Error("missing directory component");
      missing.code = "ENOENT";
      throw missing;
    }
    if (!entry.isDirectory()) throw new Error("unsafe directory component");
    process.chdir(component);
    const opened = statSync(".");
    if (entry.dev !== opened.dev || entry.ino !== opened.ino) {
      throw new Error("directory changed during traversal");
    }
  }
}

export function ensurePrivateDir(directory) {
  const originalDirectory = process.cwd();
  try {
    walkDirectory(directory, { create: true });
    chmodSync(".", 0o700);
    const entry = lstatSync(".");
    if (!entry.isDirectory() || (entry.mode & 0o7777) !== 0o700) {
      throw new Error("unsafe directory mode");
    }
  } catch (error) {
    if (error instanceof LoginCookieError) throw error;
    throw new LoginCookieError("无法安全准备组卷网本机目录，请确认目录路径真实有效且可写。");
  } finally {
    process.chdir(originalDirectory);
  }
}

function checkOutputFile(name) {
  const entry = lstatSync(name, { throwIfNoEntry: false });
  if (entry && !entry.isFile()) throw new Error("unsafe output entry");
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
    if (!info.isFile() || (info.mode & 0o7777) !== 0o600) throw new Error("unsafe lock file");
    // 子进程在继承的 fd 上取得文件锁，父进程持有同一 fd 直到关闭。
    const result = spawnSync(command, args, {
      stdio: ["ignore", "ignore", "ignore", fd],
      timeout: (LOCK_WAIT_SECONDS + 1) * 1000,
    });
    if (result.status === 75) throw new LoginCookieError("组卷网巡检正在使用登录态，请稍后重试保存。");
    if (result.status !== 0) throw new LoginCookieError("无法获取组卷网登录态文件锁。");
    const entry = lstatSync(lockName);
    if (entry.dev !== info.dev || entry.ino !== info.ino || (entry.mode & 0o7777) !== 0o600) {
      throw new Error("lock file changed");
    }
    return fd;
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

export function writePrivateJsonFile(
  file,
  payload,
  {
    maxBytes,
    useLock = false,
    tempPrefix = ".zjw-private-",
    sizeLimitMessage = "组卷网本地文件数据超过大小上限。",
    writeErrorMessage = "无法安全保存组卷网本地私有文件。请确认输出目录可写，且目录与目标文件均使用真实路径。",
  } = {},
) {
  const body = `${JSON.stringify(payload)}\n`;
  if (Buffer.byteLength(body) > maxBytes) {
    throw new LoginCookieError(sizeLimitMessage);
  }
  const originalDirectory = process.cwd();
  const target = resolve(file);
  const name = basename(target);
  const tempName = `${tempPrefix}${randomUUID()}.tmp`;
  let created = false;
  let lock;
  try {
    // Node 没有 openat。逐级核对并固定当前目录后，用相对路径完成整个同步写入。
    walkDirectory(dirname(target), { create: true });
    checkOutputFile(name);
    if (useLock) lock = acquireCookieLock(name);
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
    throw new LoginCookieError(writeErrorMessage);
  } finally {
    if (created) {
      try { unlinkSync(tempName); } catch { /* 保留原始安全错误提示 */ }
    }
    if (lock !== undefined) closeSync(lock);
    process.chdir(originalDirectory);
  }
}

export function writeCookieFile(file, payload) {
  writePrivateJsonFile(file, payload, {
    maxBytes: MAX_COOKIE_BYTES,
    useLock: true,
    tempPrefix: ".zjw-cookie-",
    sizeLimitMessage: "组卷网登录态数据超过本地文件大小上限。",
    writeErrorMessage: "无法安全保存组卷网登录态。请确认输出目录可写，且目录与目标文件均使用真实路径。",
  });
}

function normalizeCredentials(credentials) {
  const rawUser = credentials?.username;
  const rawPass = credentials?.password;
  if (typeof rawUser !== "string" || typeof rawPass !== "string") {
    throw new LoginCookieError("组卷网账号与密码必须是非空字符串。");
  }
  const username = rawUser.trim();
  const password = rawPass;
  if (!username || !password.trim() || CONTROL_CHARS.test(username) || CONTROL_CHARS.test(password)) {
    throw new LoginCookieError("组卷网账号或密码格式无效。");
  }
  return { username, password };
}

export function writeCredentialsFile(file, credentials) {
  const normalized = normalizeCredentials(credentials);
  writePrivateJsonFile(file, normalized, {
    maxBytes: MAX_CREDENTIALS_BYTES,
    useLock: false,
    tempPrefix: ".zjw-cred-",
    sizeLimitMessage: "组卷网凭据数据超过本地文件大小上限。",
    writeErrorMessage: "无法安全保存组卷网凭据。请确认输出目录可写，且目录与目标文件均使用真实路径。",
  });
}

export function readCredentialsFile(file) {
  const originalDirectory = process.cwd();
  const target = resolve(file);
  const name = basename(target);
  try {
    walkDirectory(dirname(target), { create: false });
    const entry = lstatSync(name, { throwIfNoEntry: false });
    if (!entry) throw missingPrivateError("未找到本机组卷网凭据文件。");
    if (!entry.isFile() || (entry.mode & 0o7777) !== 0o600 || entry.size > MAX_CREDENTIALS_BYTES) {
      throw new LoginCookieError("组卷网凭据文件权限不安全或超出大小限制，请确保为 0600 普通文件。");
    }
    const fd = openSync(name, constants.O_RDONLY | constants.O_NOFOLLOW);
    let raw;
    try {
      const opened = fstatSync(fd);
      if (
        !opened.isFile() ||
        (opened.mode & 0o7777) !== 0o600 ||
        opened.size > MAX_CREDENTIALS_BYTES ||
        opened.dev !== entry.dev ||
        opened.ino !== entry.ino
      ) {
        throw new LoginCookieError("组卷网凭据文件权限不安全或发生并发变更。");
      }
      raw = readFileSync(fd, "utf8");
    } finally {
      closeSync(fd);
    }
    const parsed = JSON.parse(raw);
    return normalizeCredentials(parsed);
  } catch (error) {
    if (error instanceof LoginCookieError) throw error;
    if (error?.code === "ENOENT") throw missingPrivateError("未找到本机组卷网凭据文件。");
    throw new LoginCookieError("组卷网凭据文件无法安全读取或格式无效。");
  } finally {
    process.chdir(originalDirectory);
  }
}
