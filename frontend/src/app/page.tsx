"use client";

import React, {
  useState,
  useCallback,
  useEffect,
  useMemo,
  useRef,
} from "react";
import Link from "next/link";
import { useDropzone } from "react-dropzone";
import type { AxiosError } from "axios";
import {
  cancelFile,
  uploadFile,
  getTaskStatus,
  getFileInfo,
  type FileInfo,
  type TaskStatus,
} from "@/lib/api";
import {
  ACCEPTED_DROPZONE_TYPES,
  MAX_IMPORT_FILE_SIZE,
  buildImportTree,
  formatFileSize,
  getImportFilesFromEvent,
  isSupportedImportFile,
  pathForFile,
  type ImportTreeNode,
  type UploadState,
} from "@/lib/import-workspace";

type ApiErrorResponse = { error?: { message?: string } };

type UploadEntry = {
  id: string;
  file?: File;
  path: string;
  name: string;
  size: number;
  lastModified?: number;
  uploadState: UploadState;
  fileInfo?: FileInfo;
  taskStatus?: TaskStatus;
  error?: string;
  taskId?: string;
  restored?: boolean;
};

type PersistedUploadEntry = Omit<UploadEntry, "file" | "taskStatus"> & {
  taskStatus?: Pick<
    TaskStatus,
    "task_id" | "stage" | "progress" | "status" | "message"
  >;
};

const WORKSPACE_STORAGE_KEY = "math-agent.import-workspace.v2";

const UPLOAD_STATE_LABEL: Record<UploadState, string> = {
  idle: "待上传",
  uploading: "上传中",
  polling: "解析中",
  done: "待审核",
  approved: "已初审",
  error: "失败",
};

const STAGE_LABEL: Record<string, string> = {
  preprocessing: "预处理中",
  mineru_submitting: "提交解析中",
  mineru_polling: "等待解析结果",
  normalizing: "规整中",
  splitting: "切题中",
  binding: "溯源绑定中",
  classifying: "知识点与难度分类中",
  llm_correcting: "LLM 校正中",
  review_pending: "待审核",
  failed: "失败",
  canceled: "已取消",
};

const TERMINAL_TASK_STATUSES = new Set(["succeeded", "failed", "canceled"]);

function stageLabel(value?: string | null) {
  if (!value) return "-";
  return STAGE_LABEL[value] || value;
}

function taskDetail(status?: TaskStatus) {
  if (!status?.detail_message) return "";
  return ` · ${status.detail_message}`;
}

function taskHint(status?: TaskStatus) {
  if (status?.stage === "splitting" && status.status === "running") {
    return "逐页 LLM 切题耗时较长，页数会持续推进。";
  }
  if (status?.stage === "classifying" && status.status === "running") {
    return "正在为草稿题自动关联知识点和难度。";
  }
  return "";
}

function toPersistedEntry(entry: UploadEntry): PersistedUploadEntry | null {
  if (!entry.fileInfo?.file_id && entry.uploadState === "idle") return null;
  return {
    id: entry.id,
    path: entry.path,
    name: entry.name,
    size: entry.size,
    lastModified: entry.lastModified,
    uploadState: entry.uploadState,
    fileInfo: entry.fileInfo,
    taskStatus: entry.taskStatus,
    error: entry.error,
    taskId: entry.taskId,
    restored: true,
  };
}

function loadPersistedWorkspace(): UploadEntry[] {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(WORKSPACE_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as PersistedUploadEntry[];
    return parsed.map((entry) => ({
      ...entry,
      restored: true,
      error:
        entry.uploadState === "idle"
          ? "浏览器无法恢复未上传文件，请重新选择后上传。"
          : entry.error,
    }));
  } catch {
    return [];
  }
}

function TreeView({
  node,
  level = 0,
  collapsed,
  onToggle,
  onUpload,
  onApprove,
  onRemove,
  onCancel,
}: {
  node: ImportTreeNode<UploadEntry>;
  level?: number;
  collapsed: Set<string>;
  onToggle: (path: string) => void;
  onUpload: (id: string) => void;
  onApprove: (id: string) => void;
  onRemove: (id: string) => void;
  onCancel: (id: string) => void;
}) {
  if (node.type === "file" && node.entry) {
    const entry = node.entry;
    const progress = Math.round(
      (entry.taskStatus?.progress ??
        (entry.uploadState === "done" || entry.uploadState === "approved"
          ? 1
          : 0)) * 100,
    );
    return (
      <div
        className="rounded-xl border bg-white p-3 shadow-sm"
        style={{ marginLeft: level * 16 }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate font-medium text-gray-900">📄 {node.name}</p>
            <p className="truncate text-xs text-gray-500">
              {entry.path} · {formatFileSize(entry.size)}
              {entry.restored ? " · 已从本地工作台恢复" : ""}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <span className="rounded-full bg-gray-100 px-2 py-1 text-xs text-gray-600">
              {UPLOAD_STATE_LABEL[entry.uploadState] || entry.uploadState}
            </span>
            {entry.uploadState === "idle" && entry.file && (
              <button
                onClick={() => onUpload(entry.id)}
                className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-700"
              >
                上传
              </button>
            )}
            {(entry.uploadState === "idle" || entry.uploadState === "error") &&
              !entry.taskId && (
                <button
                  onClick={(event) => {
                    event.stopPropagation();
                    onRemove(entry.id);
                  }}
                  className="rounded-lg border border-red-200 px-3 py-1.5 text-sm text-red-600 hover:bg-red-50"
                >
                  取消
                </button>
              )}
            {entry.fileInfo?.file_id && entry.uploadState !== "approved" && (
              <button
                onClick={(event) => {
                  event.stopPropagation();
                  onCancel(entry.id);
                }}
                className="rounded-lg border border-red-200 px-3 py-1.5 text-sm text-red-600 hover:bg-red-50"
              >
                取消
              </button>
            )}
            {entry.uploadState === "done" && (
              <button
                onClick={() => onApprove(entry.id)}
                className="rounded-lg bg-emerald-600 px-3 py-1.5 text-sm text-white hover:bg-emerald-700"
              >
                标记已初审
              </button>
            )}
            {entry.fileInfo?.file_id && (
              <Link
                href={`/review?file_id=${entry.fileInfo.file_id}`}
                className="rounded-lg border px-3 py-1.5 text-sm text-blue-700 hover:bg-blue-50"
              >
                进入审核
              </Link>
            )}
          </div>
        </div>
        {(entry.uploadState === "uploading" ||
          entry.uploadState === "polling" ||
          entry.uploadState === "done" ||
          entry.uploadState === "approved") && (
          <div className="mt-3">
            <div className="h-2 overflow-hidden rounded-full bg-gray-100">
              <div
                className="h-full rounded-full bg-blue-600 transition-all"
                style={{ width: `${progress}%` }}
              />
            </div>
            <p className="mt-1 text-xs text-gray-500">
              阶段：
              {stageLabel(entry.taskStatus?.stage || entry.fileInfo?.parse_status)} ·
              进度：{progress}%{taskDetail(entry.taskStatus)}
            </p>
            {taskHint(entry.taskStatus) && (
              <p className="mt-1 text-xs text-blue-600">
                {taskHint(entry.taskStatus)}
              </p>
            )}
          </div>
        )}
        {entry.fileInfo && (
          <p className="mt-2 text-xs text-gray-500">
            草稿 {entry.fileInfo.draft_count} 题，低置信{" "}
            {entry.fileInfo.low_confidence_count} 题
          </p>
        )}
        {entry.error && (
          <p className="mt-2 text-sm text-red-600">{entry.error}</p>
        )}
      </div>
    );
  }

  const isCollapsed = collapsed.has(node.path);
  return (
    <div className="space-y-2" style={{ marginLeft: level * 12 }}>
      {node.path && (
        <button
          onClick={() => onToggle(node.path)}
          className="flex w-full items-center justify-between rounded-xl bg-slate-100 px-3 py-2 text-left font-medium text-slate-800 hover:bg-slate-200"
        >
          <span>
            {isCollapsed ? "▶" : "▼"} 📁 {node.name}
          </span>
          <span className="text-xs text-slate-500">
            {node.children.length} 项
          </span>
        </button>
      )}
      {!isCollapsed &&
        node.children.map((child) => (
          <TreeView
            key={`${child.type}-${child.path}`}
            node={child}
            level={node.path ? level + 1 : level}
            collapsed={collapsed}
            onToggle={onToggle}
            onUpload={onUpload}
            onApprove={onApprove}
            onRemove={onRemove}
            onCancel={onCancel}
          />
        ))}
    </div>
  );
}

export default function UploadPage() {
  const [files, setFiles] = useState<UploadEntry[]>([]);
  const [workspaceRestored, setWorkspaceRestored] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [toast, setToast] = useState("");
  const folderInputRef = useRef<HTMLInputElement>(null);
  const pollRefs = useRef<Map<string, NodeJS.Timeout>>(new Map());

  const addFiles = useCallback((acceptedFiles: File[]) => {
    const incoming = acceptedFiles
      .filter(isSupportedImportFile)
      .map((file) => ({
        id: `${pathForFile(file)}-${file.size}-${file.lastModified}-${crypto.randomUUID()}`,
        file,
        path: pathForFile(file),
        name: file.name,
        size: file.size,
        lastModified: file.lastModified,
        uploadState: "idle" as const,
      }));
    setFiles((prev) => {
      const seen = new Set(prev.map((entry) => `${entry.path}-${entry.size}`));
      return [
        ...prev,
        ...incoming.filter((entry) => !seen.has(`${entry.path}-${entry.size}`)),
      ];
    });
  }, []);

  const onDrop = useCallback(
    (acceptedFiles: File[]) => addFiles(acceptedFiles),
    [addFiles],
  );
  const { getRootProps, getInputProps, isDragActive, fileRejections } =
    useDropzone({
      onDrop,
      getFilesFromEvent: getImportFilesFromEvent,
      accept: ACCEPTED_DROPZONE_TYPES,
      maxSize: MAX_IMPORT_FILE_SIZE,
      noClick: false,
    });

  const stats = useMemo(
    () => ({
      total: files.length,
      done: files.filter(
        (f) => f.uploadState === "done" || f.uploadState === "approved",
      ).length,
      approved: files.filter((f) => f.uploadState === "approved").length,
      size: files.reduce((sum, f) => sum + f.size, 0),
    }),
    [files],
  );
  const tree = useMemo(() => buildImportTree(files), [files]);

  const patchEntry = useCallback((id: string, patch: Partial<UploadEntry>) =>
    setFiles((prev) =>
      prev.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)),
    ), []);

  const startPolling = useCallback(
    (id: string, taskId: string, fileId: string) => {
      if (pollRefs.current.has(taskId)) return;
      const interval = setInterval(async () => {
        try {
          const status = await getTaskStatus(taskId);
          patchEntry(id, { taskStatus: status });
          if (TERMINAL_TASK_STATUSES.has(status.status)) {
            clearInterval(interval);
            pollRefs.current.delete(taskId);
            if (status.status === "canceled") {
              setFiles((prev) => prev.filter((entry) => entry.id !== id));
              return;
            }
            const info = await getFileInfo(fileId);
            patchEntry(id, {
              uploadState: status.status === "failed" ? "error" : "done",
              fileInfo: info,
              error: status.status === "failed" ? "解析任务失败" : undefined,
            });
          }
        } catch {
          // keep polling through transient backend hiccups
        }
      }, 3000);
      pollRefs.current.set(taskId, interval);
    },
    [patchEntry],
  );

  const handleUpload = useCallback(
    async (id: string) => {
      const entry = files.find((item) => item.id === id);
      if (!entry) return;
      patchEntry(id, { uploadState: "uploading", error: undefined });
      if (!entry.file) {
        patchEntry(id, {
          uploadState: "error",
          error:
            "该记录是从本地工作台恢复的历史项，无法重新上传文件内容；如需重传请重新选择原文件。",
        });
        return;
      }
      try {
        const result = await uploadFile(entry.file);
        patchEntry(id, {
          uploadState: "polling",
          taskId: result.task_id,
          fileInfo: {
            file_id: result.file_id,
            filename: entry.name,
            file_type: "",
            parse_status: result.parse_status,
            draft_count: 0,
            low_confidence_count: 0,
            created_at: "",
            updated_at: "",
          },
        });
        startPolling(id, result.task_id, result.file_id);
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        patchEntry(id, {
          uploadState: "error",
          error: error.response?.data?.error?.message || error.message,
        });
      }
    },
    [files, patchEntry, startPolling],
  );

  const uploadAll = () =>
    files
      .filter(
        (entry) =>
          Boolean(entry.file) &&
          (entry.uploadState === "idle" || entry.uploadState === "error"),
      )
      .forEach((entry) => void handleUpload(entry.id));
  const approveEntry = (id: string) =>
    patchEntry(id, { uploadState: "approved" });
  const removeEntry = useCallback((id: string) => {
    setFiles((prev) => prev.filter((entry) => entry.id !== id));
  }, []);
  const cancelEntry = useCallback(
    async (id: string) => {
      const entry = files.find((item) => item.id === id);
      if (!entry) return;
      if (entry.taskId) {
        const interval = pollRefs.current.get(entry.taskId);
        if (interval) {
          clearInterval(interval);
          pollRefs.current.delete(entry.taskId);
        }
      }
      if (!entry.fileInfo?.file_id) {
        removeEntry(id);
        return;
      }
      patchEntry(id, { error: "正在取消并清理临时文件..." });
      try {
        await cancelFile(entry.fileInfo.file_id);
        setFiles((prev) => prev.filter((item) => item.id !== id));
        setToast("已取消导入，并清理上传文件与解析中间结果。");
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        patchEntry(id, {
          error: error.response?.data?.error?.message || error.message,
        });
      }
    },
    [files, patchEntry, removeEntry],
  );
  const approveAll = () => {
    setFiles((prev) =>
      prev.map((entry) =>
        entry.uploadState === "done"
          ? { ...entry, uploadState: "approved" }
          : entry,
      ),
    );
    setToast("已一键标记所有解析完成文件，可继续进入草稿审核进行精修。");
  };

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const restored = loadPersistedWorkspace();
      setFiles(restored);
      setWorkspaceRestored(true);

      restored.forEach((entry) => {
        const fileId = entry.fileInfo?.file_id;
        const taskId = entry.taskId;
        if (!fileId) return;

        if (taskId && ["uploading", "polling"].includes(entry.uploadState)) {
          void (async () => {
            try {
              const status = await getTaskStatus(taskId);
              patchEntry(entry.id, { taskStatus: status, uploadState: "polling" });
              if (TERMINAL_TASK_STATUSES.has(status.status)) {
                if (status.status === "canceled") {
                  setFiles((prev) => prev.filter((item) => item.id !== entry.id));
                  return;
                }
                const info = await getFileInfo(fileId);
                patchEntry(entry.id, {
                  uploadState: status.status === "failed" ? "error" : "done",
                  fileInfo: info,
                  error: status.status === "failed" ? "解析任务失败" : undefined,
                });
              } else {
                startPolling(entry.id, taskId, fileId);
              }
            } catch {
              startPolling(entry.id, taskId, fileId);
            }
          })();
          return;
        }

        if (entry.uploadState === "done" || entry.uploadState === "approved") {
          void getFileInfo(fileId)
            .then((info) => patchEntry(entry.id, { fileInfo: info }))
            .catch(() => undefined);
        }
      });
    }, 0);

    return () => window.clearTimeout(timer);
  }, [patchEntry, startPolling]);

  useEffect(() => {
    if (!workspaceRestored) return;
    const persisted = files
      .map(toPersistedEntry)
      .filter((entry): entry is PersistedUploadEntry => Boolean(entry));
    if (persisted.length === 0) {
      window.localStorage.removeItem(WORKSPACE_STORAGE_KEY);
      return;
    }
    window.localStorage.setItem(
      WORKSPACE_STORAGE_KEY,
      JSON.stringify(persisted.slice(-30)),
    );
  }, [files, workspaceRestored]);

  useEffect(() => {
    const pollIntervals = pollRefs.current;
    return () => pollIntervals.forEach((interval) => clearInterval(interval));
  }, []);

  return (
    <main className="min-h-screen bg-gradient-to-br from-slate-50 via-white to-blue-50 p-8">
      <div className="mx-auto max-w-7xl space-y-8">
        <header className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-sm font-semibold text-blue-600">
              Frontend Enhancement Lab
            </p>
            <h1 className="text-3xl font-bold text-slate-950">
              题库 MVP — 文件上传
            </h1>
            <p className="mt-2 text-slate-600">
              支持递归导入、解析进度追踪、本地工作台恢复和审核入口保留；返回上传页后仍能找到已上传文件继续审核。
            </p>
          </div>
          <nav className="flex gap-3 text-sm">
            <Link
              href="/questions"
              className="rounded-full border bg-white px-4 py-2 text-blue-700 hover:bg-blue-50"
            >
              浏览题库
            </Link>
            <Link
              href="/review"
              className="rounded-full border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50"
            >
              审核页
            </Link>
            <a
              href="#workspace"
              className="rounded-full border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50"
            >
              导入工作台
            </a>
          </nav>
        </header>

        <section className="grid gap-4 md:grid-cols-4">
          {[
            ["待处理文件", stats.total],
            ["完成导入", stats.done],
            ["已初审", stats.approved],
            ["总大小", formatFileSize(stats.size)],
          ].map(([label, value]) => (
            <div
              key={label}
              className="rounded-2xl border bg-white p-5 shadow-sm"
            >
              <p className="text-sm text-slate-500">{label}</p>
              <p className="mt-2 text-2xl font-bold text-slate-900">{value}</p>
            </div>
          ))}
        </section>

        <section className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
          <div className="rounded-3xl border bg-white p-6 shadow-sm">
            <div
              {...getRootProps()}
              className={`cursor-pointer rounded-3xl border-2 border-dashed p-12 text-center transition ${isDragActive ? "border-blue-500 bg-blue-50" : "border-slate-300 hover:border-blue-400 hover:bg-blue-50/40"}`}
            >
              <input {...getInputProps()} />
              <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-2xl bg-blue-100 text-3xl">
                📚
              </div>
              <p className="text-lg font-semibold text-slate-900">
                拖拽文件/文件夹到此处，或点击选择文件
              </p>
              <p className="mt-2 text-sm text-slate-500">
                支持 PDF, DOCX, PNG, JPG, WebP（最大
                100MB）；拖拽目录时会递归读取所有子文件夹。
              </p>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <button
                onClick={() => folderInputRef.current?.click()}
                className="rounded-xl border px-4 py-2 text-sm font-medium hover:bg-slate-50"
              >
                选择整个文件夹
              </button>
              <button
                onClick={uploadAll}
                disabled={
                  !files.some(
                    (f) =>
                      Boolean(f.file) &&
                      (f.uploadState === "idle" || f.uploadState === "error"),
                  )
                }
                className="rounded-xl bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40"
              >
                一键上传待处理
              </button>
              <button
                onClick={approveAll}
                disabled={!files.some((f) => f.uploadState === "done")}
                className="rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                一键标记初审完成
              </button>
              <button
                onClick={() => setFiles([])}
                className="rounded-xl border px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50"
              >
                清空
              </button>
              <input
                ref={folderInputRef}
                type="file"
                multiple
                className="hidden"
                {...{ webkitdirectory: "", directory: "" }}
                onChange={(event) => {
                  addFiles(Array.from(event.target.files || []));
                  event.target.value = "";
                }}
              />
            </div>
            {fileRejections.length > 0 && (
              <div className="mt-3 rounded-xl bg-red-50 p-3 text-sm text-red-700">
                {fileRejections.length} 个文件因类型或大小限制被拒绝。
              </div>
            )}
            {toast && (
              <div className="mt-3 rounded-xl bg-emerald-50 p-3 text-sm text-emerald-700">
                {toast}
              </div>
            )}
          </div>

          <aside className="rounded-3xl border bg-slate-950 p-6 text-white shadow-sm">
            <h2 className="text-xl font-semibold">交互增强</h2>
            <ul className="mt-4 space-y-3 text-sm text-slate-200">
              <li>✅ 递归目录导入：支持文件夹里的文件夹。</li>
              <li>✅ 折叠式目录预览：按真实路径还原层级。</li>
              <li>✅ 批量动作：一键上传、标记初审、快速进入草稿审核。</li>
              <li>
                ✅ 工作台持久化：已上传 file_id 会写入
                localStorage，返回后无需重传即可继续审核。
              </li>
              <li>✅ 任务进度联动：轮询解析状态并展示低置信题量。</li>
            </ul>
          </aside>
        </section>

        {files.length > 0 && (
          <section
            id="workspace"
            className="rounded-3xl border bg-white p-6 shadow-sm"
          >
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-xl font-semibold text-slate-900">
                  导入工作台
                </h2>
                <p className="mt-1 text-sm text-slate-500">
                  已上传记录会自动保存到本机浏览器，返回本页后仍可通过 file_id
                  进入审核。
                </p>
              </div>
              <button
                onClick={() => setCollapsed(new Set())}
                className="text-sm text-blue-700 hover:underline"
              >
                全部展开
              </button>
            </div>
            <TreeView
              node={tree}
              collapsed={collapsed}
              onToggle={(path) =>
                setCollapsed((prev) => {
                  const next = new Set(prev);
                  if (next.has(path)) next.delete(path);
                  else next.add(path);
                  return next;
                })
              }
              onUpload={handleUpload}
              onApprove={approveEntry}
              onRemove={removeEntry}
              onCancel={cancelEntry}
            />
          </section>
        )}
      </div>
    </main>
  );
}
