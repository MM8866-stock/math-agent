import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import {
  chmodSync, lstatSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { resolveCookiePath, selectCookies, writeCookieFile } from "./login-cookie.mjs";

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
