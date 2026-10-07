// 模块职责：项目开发、运行与验收脚本（scripts/zjw/collector.mjs）。

import { chromium } from "playwright";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { createHash } from "node:crypto";
import { intArg, parseArgs, requireArg } from "./args.mjs";

const DETAIL_RE = /\/\d+p\d+\.html(?:[?#].*)?$/;
const BLOCKED_RE = /(请先登录|登录后|需要登录|验证码|付费|会员|访问受限|captcha|login required|paywall)/i;
const DETAIL_CONTENT_RE = /(试卷详情页|整体难度|试卷分析|细目表分析|一、|1\.\s|答案|解析)/;

const args = parseArgs(process.argv.slice(2));
const sourceUrl = requireArg(args, "url");
const limit = intArg(args, "limit", 10);
const delayMs = intArg(args, "delay-ms", 5000);
const reportPath = resolve(requireArg(args, "report"));
const outputDir = resolve(String(args["output-dir"] || dirname(reportPath)));
const skipFile = args["skip-file"] ? resolve(String(args["skip-file"])) : null;

if (delayMs < 5000) {
  throw new Error("--delay-ms must be at least 5000 for real collection");
}

const skipUrls = await readSkipFile(skipFile);
await mkdir(outputDir, { recursive: true });
await mkdir(dirname(reportPath), { recursive: true });

const report = {
  source: "playwright_collector",
  network_access: true,
  inputs: [],
  saved_files: []
};

const browser = await chromium.launch({ headless: true });
try {
  const page = await browser.newPage();
  if (skipUrls.has(stripFragment(sourceUrl))) {
    report.inputs.push({
      submitted_url: sourceUrl,
      page_type: classifyUrl(sourceUrl),
      status: "skipped",
      discovered_urls: []
    });
  } else {
    await page.goto(sourceUrl, { waitUntil: "networkidle", timeout: 60000 });
    const bodyText = await page.locator("body").innerText().catch(() => "");
    if (DETAIL_RE.test(new URL(sourceUrl).pathname)) {
      if (BLOCKED_RE.test(bodyText) && !DETAIL_CONTENT_RE.test(bodyText)) {
        report.inputs.push({
          submitted_url: sourceUrl,
          page_type: "detail",
          status: "blocked",
          discovered_urls: [],
          blocked_reason: "access_limited"
        });
      } else {
        const html = await page.content();
        const filename = `${stableName(sourceUrl)}.html`;
        const target = resolve(outputDir, filename);
        await writeFile(target, html, "utf8");
        report.saved_files.push(target);
        report.inputs.push({
          submitted_url: sourceUrl,
          page_type: "detail",
          status: "discovered",
          discovered_urls: [stripFragment(sourceUrl)],
          raw_html_path: target
        });
      }
    } else {
      const discovered = await page.$$eval("a[href]", (anchors) =>
        anchors.map((anchor) => anchor.href)
      );
      const detailUrls = unique(
        discovered.filter((href) => DETAIL_RE.test(new URL(href).pathname)).map(stripFragment)
      )
        .filter((href) => !skipUrls.has(href))
        .slice(0, limit);
      if (detailUrls.length === 0 && BLOCKED_RE.test(bodyText)) {
        report.inputs.push({
          submitted_url: sourceUrl,
          page_type: "list",
          status: "blocked",
          discovered_urls: [],
          blocked_reason: "access_limited"
        });
      } else {
        report.inputs.push({
          submitted_url: sourceUrl,
          page_type: "list",
          status: "discovered",
          discovered_urls: detailUrls
        });
      }
    }
  }
} catch (error) {
  report.inputs.push({
    submitted_url: sourceUrl,
    page_type: "unknown",
    status: "failed",
    discovered_urls: [],
    error_message: error instanceof Error ? error.message : String(error)
  });
} finally {
  await browser.close();
}

await writeFile(reportPath, `${JSON.stringify(report, null, 2)}\n`, "utf8");

function classifyUrl(url) {
  return DETAIL_RE.test(new URL(url).pathname) ? "detail" : "list";
}

function stripFragment(url) {
  const parsed = new URL(url);
  parsed.hash = "";
  return parsed.toString();
}

function unique(values) {
  return [...new Set(values)];
}

function stableName(value) {
  return createHash("sha256").update(value).digest("hex").slice(0, 24);
}

async function readSkipFile(path) {
  if (!path) {
    return new Set();
  }
  const content = await readFile(path, "utf8").catch(() => "");
  return new Set(content.split(/\r?\n/).map((line) => line.trim()).filter(Boolean));
}
