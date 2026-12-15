import { PAGE_HOST, selectCookies } from "./session-files.mjs";

export const HOME_URL = `https://${PAGE_HOST}/`;
export const PAGE_ORIGIN = `https://${PAGE_HOST}`;
export const LOGIN_URL = `https://${PAGE_HOST}/login?returnUrl=${encodeURIComponent(HOME_URL)}`;
export const PROBE_PATH = "/zujuan-api/user";
export const ALLOWED_LOGIN_ORIGINS = new Set([
  "https://sso.zxxk.com",
  PAGE_ORIGIN,
]);

export const BROWSER_VIEWPORT = Object.freeze({ width: 1024, height: 700 });
export const BROWSER_USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) " +
  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

/**
 * 构建持久化 Chromium 上下文配置，使前端登录与后台静默续登共享一致的桌面指纹。
 */
export function buildPersistentContextOptions({ headless = true } = {}) {
  return {
    headless: Boolean(headless),
    acceptDownloads: false,
    viewport: BROWSER_VIEWPORT,
    deviceScaleFactor: 1,
    userAgent: BROWSER_USER_AGENT,
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
  };
}

const USER_SCRIPT_PREFIX = /^\s*var\s+isvisitor\s*=\s*false\s*,\s*userinfo\s*=\s*/;

function extractLeadingJsonObject(source) {
  if (!source.startsWith("{")) return null;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let index = 0; index < source.length; index += 1) {
    const ch = source[index];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === "\"") inString = false;
      continue;
    }
    if (ch === "\"") {
      inString = true;
      continue;
    }
    if (ch === "{") depth += 1;
    else if (ch === "}") {
      depth -= 1;
      if (depth === 0) {
        const trailing = source.slice(index + 1).trimStart();
        if (!trailing.startsWith(",") && !trailing.startsWith(";") && trailing !== "") {
          return null;
        }
        return JSON.parse(source.slice(0, index + 1));
      }
    }
  }
  return null;
}

export function parseUserProbeBody(text) {
  if (typeof text !== "string") return false;
  const match = USER_SCRIPT_PREFIX.exec(text);
  if (!match) return false;
  try {
    const user = extractLeadingJsonObject(text.slice(match[0].length));
    return typeof user?.UserID === "number" && Number.isInteger(user.UserID) && user.UserID > 0;
  } catch {
    return false;
  }
}

export function hasLiveUserToken(cookies, nowSec = Date.now() / 1000) {
  return selectCookies(cookies).some(
    (cookie) =>
      cookie.domain === PAGE_HOST &&
      cookie.path === "/" &&
      cookie.name === "user_token" &&
      typeof cookie.value === "string" &&
      cookie.value.trim().length > 0 &&
      (cookie.expires === -1 || cookie.expires > nowSec),
  );
}

export function isZjwAuthenticatedPageUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== "https:") return false;
    if (parsed.origin !== PAGE_ORIGIN) return false;
    if (parsed.username || parsed.password) return false;
    const path = parsed.pathname.toLowerCase();
    return !path.startsWith("/login") && !path.startsWith("/signin-cas");
  } catch {
    return false;
  }
}

export function isTrustedCredentialLoginUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol !== "https:") return false;
    if (!ALLOWED_LOGIN_ORIGINS.has(parsed.origin)) return false;
    if (parsed.username || parsed.password) return false;
    return parsed.pathname.toLowerCase().startsWith("/login");
  } catch {
    return false;
  }
}

export function isTrustedUserProbeUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    return (
      parsed.protocol === "https:" &&
      parsed.origin === PAGE_ORIGIN &&
      !parsed.username &&
      !parsed.password &&
      parsed.pathname === PROBE_PATH
    );
  } catch {
    return false;
  }
}

export async function probePageSession(context, page, nowSec = Date.now() / 1000) {
  let response = null;
  try {
    response = await page.evaluate(async () => {
      const res = await fetch("/zujuan-api/user", {
        credentials: "include",
        cache: "no-store",
      });
      return {
        ok: res.ok,
        status: res.status,
        url: res.url,
        body: res.ok ? await res.text() : "",
      };
    });
  } catch {
    response = null;
  }
  const cookies = selectCookies(await context.cookies());
  const probeOk =
    Boolean(response) &&
    typeof response === "object" &&
    response.ok === true &&
    response.status === 200 &&
    isTrustedUserProbeUrl(response.url) &&
    parseUserProbeBody(response.body);
  return {
    ok: probeOk && hasLiveUserToken(cookies, nowSec),
    cookies,
  };
}
