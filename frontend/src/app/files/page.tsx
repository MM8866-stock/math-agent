"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import type { AxiosError } from "axios";
import {
  archiveFile,
  listFiles,
  type FileInfo,
} from "@/lib/api";

type ApiErrorResponse = { error?: { message?: string } };

const STATUS_FILTERS = [
  // 文件库默认面向“已形成资产”的文件，同时保留待审/失败入口方便回溯导入问题。
  { value: "published", label: "已入库" },
  { value: "archived", label: "已归档" },
  { value: "review_pending", label: "待审核" },
  { value: "failed,partially_failed", label: "失败" },
  { value: "", label: "全部" },
];

const STATUS_LABEL: Record<string, string> = {
  // parse_status 是后端导入状态机，这里统一翻译成文件库可读标签。
  uploaded: "已上传",
  preprocessing: "预处理中",
  parsing: "解析中",
  normalizing: "分析页内容",
  splitting: "识别题目范围",
  classifying: "分类知识点与难度",
  review_pending: "待审核",
  published: "已入库",
  archived: "已归档",
  failed: "失败",
  partially_failed: "部分失败",
};

/**
 * 把文件解析状态转换为文件库中文标签。
 *
 * 参数:
 * status: 后端 parse_status 值。
 *
 * 返回:
 * 文件库列表展示用状态文本。
 */
function statusLabel(status: string) {
  return STATUS_LABEL[status] || status;
}

/**
 * 格式化文件更新时间。
 *
 * 参数:
 * value: 后端返回的日期时间字符串。
 *
 * 返回:
 * 月日时分格式文本；无值时返回占位符。
 */
function formatDate(value?: string | null) {
  if (!value) return "-";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

/**
 * 渲染文件库页面。
 *
 * 返回:
 * 支持状态筛选、文件名搜索、分页、审核跳转和归档操作的文件列表。
 */
export default function FilesPage() {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("published");
  const [page, setPage] = useState(1);
  const [pageSize] = useState(20);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<FileInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [archivingIds, setArchivingIds] = useState<Set<string>>(new Set());

  const totalPages = useMemo(
    () => Math.max(1, Math.ceil(total / pageSize)),
    [pageSize, total],
  );

  const load = useCallback(
    async (nextPage = page) => {
      // 文件库查询按文件名、状态和分页组合，归档后复用同一入口刷新当前页。
      setLoading(true);
      setError("");
      try {
        const res = await listFiles({
          q: query,
          status,
          page: nextPage,
          page_size: pageSize,
        });
        setItems(res.items);
        setTotal(res.total);
        setPage(res.page);
      } catch (err) {
        setError(err instanceof Error ? err.message : "文件查询失败");
      } finally {
        setLoading(false);
      }
    },
    [page, pageSize, query, status],
  );

  useEffect(() => {
    // 首屏立即加载默认“已入库”列表，保持与题库资产视角一致。
    const timer = window.setTimeout(() => {
      void load(1);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const handleArchive = useCallback(
    async (fileId: string) => {
      // 归档只隐藏文件资产，不删除已发布题目；成功后刷新列表让状态即时收敛。
      setArchivingIds((prev) => new Set(prev).add(fileId));
      try {
        await archiveFile(fileId);
        toast.success("文件已归档");
        void load(page);
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        toast.error(error.response?.data?.error?.message || error.message || "归档失败");
      } finally {
        setArchivingIds((prev) => {
          const next = new Set(prev);
          next.delete(fileId);
          return next;
        });
      }
    },
    [load, page],
  );

  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold text-slate-900">文件库</h1>
            <p className="mt-2 text-sm text-slate-500">
              查找已入库、已归档和待审核的导入文件。
            </p>
          </div>
          <nav className="flex flex-wrap gap-3 text-sm">
            <Link href="/" className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">
              首页
            </Link>
            <Link href="/questions" className="rounded-lg border bg-white px-4 py-2 text-blue-700 hover:bg-blue-50">
              题库浏览
            </Link>
          </nav>
        </header>

        <section className="rounded-lg border bg-white p-4 shadow-sm">
          <form
            className="grid gap-3 md:grid-cols-[1fr_180px_auto]"
            onSubmit={(event) => {
              event.preventDefault();
              void load(1);
            }}
          >
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="按文件名搜索"
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <select
              value={status}
              onChange={(event) => {
                setStatus(event.target.value);
                setPage(1);
              }}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
            >
              {STATUS_FILTERS.map((item) => (
                <option key={item.label} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
            <button className="rounded-lg bg-blue-600 px-5 py-2 text-sm font-medium text-white hover:bg-blue-700">
              查询
            </button>
          </form>
        </section>

        <section className="rounded-lg border bg-white shadow-sm">
          <div className="flex items-center justify-between border-b px-4 py-3">
            <p className="text-sm text-slate-500">共 {total} 个文件</p>
            {loading && <p className="text-sm text-blue-600">加载中...</p>}
          </div>

          {error && <div className="border-b bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>}

          <div className="divide-y">
            {items.map((file) => (
              <article key={file.file_id} className="grid gap-3 px-4 py-4 lg:grid-cols-[1fr_auto]">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="truncate text-base font-semibold text-slate-900">{file.filename}</h2>
                    <span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-600">
                      {statusLabel(file.parse_status)}
                    </span>
                  </div>
                  <div className="mt-2 grid gap-2 text-xs text-slate-500 sm:grid-cols-2 lg:grid-cols-5">
                    <span>ID：{file.file_id}</span>
                    <span>题目：{file.draft_count}</span>
                    <span>低置信：{file.low_confidence_count}</span>
                    <span>页数：{file.total_pages ?? "-"}</span>
                    <span>更新：{formatDate(file.updated_at)}</span>
                  </div>
                  {file.error?.message && (
                    <p className="mt-2 text-sm text-red-600">{file.error.message}</p>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                  {file.parse_status !== "archived" && (
                    <Link
                      href={`/review?file_id=${file.file_id}`}
                      className="rounded-lg border px-3 py-1.5 text-sm text-blue-700 hover:bg-blue-50"
                    >
                      审核
                    </Link>
                  )}
                  <Link
                    href="/questions"
                    className="rounded-lg border px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
                  >
                    题库
                  </Link>
                  {file.parse_status !== "archived" && (
                    <button
                      onClick={() => void handleArchive(file.file_id)}
                      disabled={archivingIds.has(file.file_id)}
                      className="rounded-lg border px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                    >
                      {archivingIds.has(file.file_id) ? "归档中" : "归档"}
                    </button>
                  )}
                </div>
              </article>
            ))}
            {!loading && items.length === 0 && (
              <div className="px-4 py-12 text-center text-sm text-slate-500">
                没有找到匹配文件。
              </div>
            )}
          </div>

          <div className="flex items-center justify-between border-t px-4 py-3 text-sm">
            <button
              onClick={() => void load(Math.max(1, page - 1))}
              disabled={page <= 1 || loading}
              className="rounded-lg border px-3 py-1.5 disabled:opacity-40"
            >
              上一页
            </button>
            <span className="text-slate-500">
              {page} / {totalPages}
            </span>
            <button
              onClick={() => void load(Math.min(totalPages, page + 1))}
              disabled={page >= totalPages || loading}
              className="rounded-lg border px-3 py-1.5 disabled:opacity-40"
            >
              下一页
            </button>
          </div>
        </section>
      </div>
    </main>
  );
}
