import { resolve } from "node:path";
import { createInterface } from "node:readline/promises";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import {
  LoginCookieError,
  readBackendEnv,
  resolveCredentialsPath,
  ROOT_DIR,
  writeCredentialsFile,
} from "./session-files.mjs";

function readHiddenPassword(promptText) {
  return new Promise((resolvePromise, rejectPromise) => {
    process.stdout.write(promptText);
    const chars = [];
    const stdin = process.stdin;
    const wasRaw = Boolean(stdin.isRaw);
    stdin.setEncoding("utf8");
    if (typeof stdin.setRawMode === "function") stdin.setRawMode(true);
    stdin.resume();

    const cleanup = () => {
      stdin.off("data", onData);
      stdin.off("end", onEnd);
      if (typeof stdin.setRawMode === "function") stdin.setRawMode(wasRaw);
      stdin.pause();
    };

    const onEnd = () => {
      cleanup();
      process.stdout.write("\n");
      rejectPromise(new LoginCookieError("终端输入已结束，未保存组卷网凭据。"));
    };

    const onData = (chunk) => {
      for (const ch of chunk) {
        if (ch === "\u0003") {
          cleanup();
          process.stdout.write("\n");
          rejectPromise(new LoginCookieError("已取消保存组卷网凭据。"));
          return;
        }
        if (ch === "\r" || ch === "\n") {
          cleanup();
          process.stdout.write("\n");
          resolvePromise(chars.join(""));
          return;
        }
        if (ch === "\u0004") {
          cleanup();
          process.stdout.write("\n");
          if (chars.length > 0) resolvePromise(chars.join(""));
          else rejectPromise(new LoginCookieError("已取消保存组卷网凭据。"));
          return;
        }
        if (ch === "\u007f" || ch === "\b") {
          chars.pop();
          continue;
        }
        if (ch === "\u001b") {
          // 忽略转义序列的起始控制符，避免误写入密码。
          return;
        }
        if (ch >= " ") {
          chars.push(ch);
        }
      }
    };

    stdin.on("data", onData);
    stdin.on("end", onEnd);
  });
}

async function promptCredentials() {
  const input = createInterface({ input: process.stdin, output: process.stdout });
  let username;
  try {
    username = await input.question("请输入组卷网账号（手机号/用户名/邮箱）：");
  } catch {
    throw new LoginCookieError("终端已关闭，未保存组卷网凭据。");
  } finally {
    input.close();
  }
  const password = await readHiddenPassword("请输入组卷网密码（输入时不显示，回车确认）：");
  return { username, password };
}

async function main() {
  let args;
  try {
    args = parseArgs({
      options: {
        out: { type: "string" },
        help: { type: "boolean", short: "h" },
      },
    }).values;
    if (args.out !== undefined && !args.out.trim()) throw new Error();
  } catch {
    throw new LoginCookieError("用法：node scripts/zjw/set-credentials.mjs [--out <path>]");
  }
  if (args.help) {
    console.log("用法：node scripts/zjw/set-credentials.mjs [--out <path>]");
    return;
  }
  if (!process.stdin.isTTY) {
    throw new LoginCookieError("请在交互式终端运行组卷网凭据配置脚本。");
  }

  const config = readBackendEnv();
  const target = resolveCredentialsPath({
    out: args.out,
    envPath: process.env.ZJW_CREDENTIALS_FILE,
    dotenvPath: config.ZJW_CREDENTIALS_FILE,
    cwd: process.cwd(),
    rootDir: ROOT_DIR,
  });
  const credentials = await promptCredentials();
  writeCredentialsFile(target, credentials);
  console.log("组卷网本机凭据已以 0600 私有权限安全保存。");
  const configuredTarget = config.ZJW_CREDENTIALS_FILE?.trim();
  if (!configuredTarget || resolve(ROOT_DIR, "backend", configuredTarget) !== target) {
    console.log("请确认 backend/.env 中的 ZJW_CREDENTIALS_FILE 指向本文件，使用默认路径时可填写 ../.runtime/zjw-credentials.json。");
  }
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  main().catch((error) => {
    console.error(error instanceof LoginCookieError ? error.message : "组卷网凭据配置脚本执行失败。");
    process.exitCode = 1;
  });
}
