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
import { toast } from "sonner";
import type { AxiosError } from "axios";
import {
  cancelFile,
  archiveFile,
  retryFile,
  updateFile,
  uploadFile,
  getTaskStatus,
  getFileInfo,
  type FileInfo,
  type TaskStatus,
  type UploadMetadata,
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

const PARSE_STATUS_LABEL: Record<string, string> = {
  pending: "待处理",
  uploaded: "已上传",
  preprocessing: "预处理中",
  parsing: "解析中",
  normalizing: "分析页内容",
  splitting: "识别题目范围",
  classifying: "分类知识点与难度",
  llm_correcting: "校正中",
  review_pending: "待审核",
  published: "已入库",
  failed: "失败",
  partially_failed: "部分失败",
};

const MANUAL_PARSE_STATUS_OPTIONS = [
  "pending",
  "uploaded",
  "preprocessing",
  "parsing",
  "normalizing",
  "splitting",
  "classifying",
  "review_pending",
  "published",
  "failed",
  "partially_failed",
];

const STAGE_LABEL: Record<string, string> = {
  mineru: "MinerU 解析",
  split: "切题",
  classify: "分类",
  preprocessing: "预处理中",
  mineru_submitting: "提交解析中",
  mineru_polling: "等待解析结果",
  normalizing: "分析页内容",
  splitting: "识别题目范围 / 切分题目",
  binding: "绑定原文",
  classifying: "分类知识点与难度",
  llm_correcting: "校正中",
  review_pending: "待审核",
  failed: "失败",
  canceled: "已取消",
};

const TERMINAL_TASK_STATUSES = new Set(["succeeded", "failed", "canceled"]);
const LIBRARY_FILE_STATUSES = new Set(["published", "archived"]);

function isLibraryFileStatus(status?: string | null) {
  return Boolean(status && LIBRARY_FILE_STATUSES.has(status));
}

function stageLabel(value?: string | null) {
  if (!value) return "-";
  return STAGE_LABEL[value] || PARSE_STATUS_LABEL[value] || value;
}

function parseStatusLabel(value?: string | null) {
  if (!value) return "待处理";
  return PARSE_STATUS_LABEL[value] || value;
}

function uploadStateFromParseStatus(status?: string | null): UploadState {
  if (status === "failed" || status === "partially_failed") return "error";
  if (status === "review_pending" || status === "published") return "done";
  if (!status || status === "pending") return "idle";
  return "polling";
}

function taskDetail(status?: TaskStatus) {
  if (!status?.detail_message) return "";
  return ` · ${status.detail_message}`;
}

function taskHint(status?: TaskStatus) {
  if (status?.stage === "splitting" && status.status === "running") {
    return "正在识别题目范围并切分题目，页数会持续推进。";
  }
  if (status?.stage === "classifying" && status.status === "running") {
    return "正在为草稿题自动关联知识点和难度，题目数会批量推进。";
  }
  return "";
}

function stageStatusLabel(status?: string) {
  if (status === "running") return "进行中";
  if (status === "succeeded") return "已完成";
  if (status === "failed") return "失败";
  if (status === "canceled") return "已取消";
  return "待处理";
}

function toPersistedEntry(entry: UploadEntry): PersistedUploadEntry | null {
  if (!entry.fileInfo?.file_id && entry.uploadState === "idle") return null;
  if (isLibraryFileStatus(entry.fileInfo?.parse_status)) return null;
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
    return parsed
      .filter((entry) => !isLibraryFileStatus(entry.fileInfo?.parse_status))
      .map((entry) => ({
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
  onArchive,
  onRetryStage,
  manualStatuses,
  savingStatusIds,
  onManualStatusChange,
  onSaveManualStatus,
}: {
  node: ImportTreeNode<UploadEntry>;
  level?: number;
  collapsed: Set<string>;
  onToggle: (path: string) => void;
  onUpload: (id: string) => void;
  onApprove: (id: string) => void;
  onRemove: (id: string) => void;
  onCancel: (id: string) => void;
  onArchive: (id: string) => void;
  onRetryStage: (id: string, mode: "mineru" | "split" | "classify") => void;
  manualStatuses: Record<string, string>;
  savingStatusIds: Set<string>;
  onManualStatusChange: (id: string, status: string) => void;
  onSaveManualStatus: (id: string) => void;
}) {
  if (node.type === "file" && node.entry) {
    const entry = node.entry;
    const selectedStatus =
      manualStatuses[entry.id] ?? entry.fileInfo?.parse_status ?? "pending";
    const progress = Math.round(
      (entry.taskStatus?.progress ??
        (entry.uploadState === "done" || entry.uploadState === "approved"
          ? 1
          : 0)) * 100,
    );
    return (
      <div
        className="rounded-2xl border border-slate-100 bg-white shadow-sm hover:shadow-md transition-shadow p-5"
        style={{ marginLeft: level * 16 }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate font-medium text-gray-900">{node.name}</p>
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
                  移除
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
                取消导入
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
              <>
                <Link
                  href={`/review?file_id=${entry.fileInfo.file_id}`}
                  className="rounded-lg border px-3 py-1.5 text-sm text-blue-700 hover:bg-blue-50"
                >
                  进入审核
                </Link>
                <button
                  onClick={() => onArchive(entry.id)}
                  className="rounded-lg border px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
                >
                  归档
                </button>
              </>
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
            <PipelineStages
              status={entry.taskStatus}
              onRetry={(mode) => onRetryStage(entry.id, mode)}
            />
          </div>
        )}
        {entry.fileInfo && (
          <div className="mt-3 grid gap-3 border-t border-slate-100 pt-3 md:grid-cols-[1fr_auto]">
            <div className="grid gap-2 text-xs text-gray-500 sm:grid-cols-2 lg:grid-cols-4">
              <span>文件状态：{parseStatusLabel(entry.fileInfo.parse_status)}</span>
              <span>草稿：{entry.fileInfo.draft_count} 题</span>
              <span>低置信：{entry.fileInfo.low_confidence_count} 题</span>
              <span className="truncate">ID：{entry.fileInfo.file_id}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label
                className="text-xs text-slate-500"
                htmlFor={`status-${entry.id}`}
              >
                人工状态
              </label>
              <select
                id={`status-${entry.id}`}
                value={selectedStatus}
                onChange={(event) =>
                  onManualStatusChange(entry.id, event.target.value)
                }
                className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm text-slate-800"
              >
                {MANUAL_PARSE_STATUS_OPTIONS.map((status) => (
                  <option key={status} value={status}>
                    {parseStatusLabel(status)}
                  </option>
                ))}
              </select>
              <button
                onClick={() => onSaveManualStatus(entry.id)}
                disabled={
                  savingStatusIds.has(entry.id) ||
                  selectedStatus === entry.fileInfo.parse_status
                }
                className="rounded-lg border px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                {savingStatusIds.has(entry.id) ? "保存中" : "保存状态"}
              </button>
            </div>
          </div>
        )}
        {entry.fileInfo?.error?.message && (
          <p className="mt-2 text-sm text-red-600">
            {entry.fileInfo.error.message}
          </p>
        )}
        {entry.fileInfo?.quality_warnings?.length ? (
          <div className="mt-3 space-y-1 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">
            {entry.fileInfo.quality_warnings.map((warning) => (
              <p key={warning}>{warning}</p>
            ))}
          </div>
        ) : null}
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
            {isCollapsed ? "展开" : "收起"} · {node.name}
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
            onArchive={onArchive}
            onRetryStage={onRetryStage}
            manualStatuses={manualStatuses}
            savingStatusIds={savingStatusIds}
            onManualStatusChange={onManualStatusChange}
            onSaveManualStatus={onSaveManualStatus}
          />
        ))}
    </div>
  );
}

function PipelineStages({ status, onRetry }: { status?: TaskStatus; onRetry?: (mode: "mineru" | "split" | "classify") => void }) {
  if (!status?.steps?.length) return null;
  return (
    <div className="mt-3 grid gap-2 sm:grid-cols-3">
      {status.steps.map((step) => (
        <div key={step.step} className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="font-medium text-slate-700">{stageLabel(step.step)}</span>
            <span className="text-slate-500">{stageStatusLabel(step.status)}</span>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-200">
            <div className="h-full rounded-full bg-blue-600" style={{ width: `${Math.round((step.progress ?? 0) * 100)}%` }} />
          </div>
          <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
            <span>{Math.round((step.progress ?? 0) * 100)}%</span>
            {step.status === "failed" && onRetry ? (
              <button
                className="text-blue-700 hover:underline"
                onClick={() => onRetry(step.step as "mineru" | "split" | "classify")}
              >
                重试
              </button>
            ) : null}
          </div>
          {step.error ? <p className="mt-1 text-[11px] text-red-600">{step.error}</p> : null}
        </div>
      ))}
    </div>
  );
}

export default function UploadPage() {
  const [files, setFiles] = useState<UploadEntry[]>([]);
  const [workspaceRestored, setWorkspaceRestored] = useState(false);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [uploadMeta, setUploadMeta] = useState<UploadMetadata>({
    subject: "math",
    stage: "high_school",
    license_type: "self",
  });
  const [manualStatuses, setManualStatuses] = useState<Record<string, string>>(
    {},
  );
  const [savingStatusIds, setSavingStatusIds] = useState<Set<string>>(
    new Set(),
  );
  const [fileRejections, setFileRejections] = useState<File[]>([]);
  const fileInputRef = useRef<HTMLInputElement>(null);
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
  const openFilePicker = useCallback(() => {
    fileInputRef.current?.click();
  }, []);
  const handleDropzoneClick = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      const target = event.target as HTMLElement;
      if (target.closest("button")) return;
      openFilePicker();
    },
    [openFilePicker],
  );
  const { getRootProps, getInputProps, isDragActive } =
    useDropzone({
      onDrop,
      getFilesFromEvent: getImportFilesFromEvent,
      accept: ACCEPTED_DROPZONE_TYPES,
      maxSize: MAX_IMPORT_FILE_SIZE,
      noClick: true,
      onDropRejected: (rejections) => setFileRejections(rejections.map(r => r.file)),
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

  const deleteEntry = useCallback((id: string) => {
    setFiles((prev) => prev.filter((entry) => entry.id !== id));
  }, []);

  const updateUploadMeta = useCallback(
    (field: keyof UploadMetadata, value: string) => {
      setUploadMeta((prev) => ({
        ...prev,
        [field]:
          field === "source_year"
            ? value
              ? Number(value)
              : undefined
            : value || undefined,
      }));
    },
    [],
  );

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
              deleteEntry(id);
              return;
            }
            const info = await getFileInfo(fileId);
            if (isLibraryFileStatus(info.parse_status)) {
              deleteEntry(id);
              toast.success("文件已入库，可在文件库中查看。");
              return;
            }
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
    [patchEntry, deleteEntry],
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
        const result = await uploadFile(entry.file, uploadMeta);
        patchEntry(id, {
          uploadState: "polling",
          taskId: result.task_id,
          fileInfo: {
            file_id: result.file_id,
            filename: entry.name,
            file_type: "",
            subject: uploadMeta.subject,
            stage: uploadMeta.stage,
            grade: uploadMeta.grade,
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
    [files, patchEntry, startPolling, uploadMeta],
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
    deleteEntry(id);
  }, [deleteEntry]);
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
        deleteEntry(id);
        return;
      }
      patchEntry(id, { error: "正在取消并清理临时文件..." });
      try {
        await cancelFile(entry.fileInfo.file_id);
        deleteEntry(id);
        toast.success("已取消导入，并清理上传文件与解析中间结果。");
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        patchEntry(id, {
          error: error.response?.data?.error?.message || error.message,
        });
      }
    },
    [files, patchEntry, deleteEntry],
  );
  const archiveEntry = useCallback(
    async (id: string) => {
      const entry = files.find((item) => item.id === id);
      if (!entry?.fileInfo?.file_id) return;

      try {
        await archiveFile(entry.fileInfo.file_id);
        deleteEntry(id);
        toast.success("文件已归档");
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        toast.error(error.response?.data?.error?.message || error.message || "归档失败");
      }
    },
    [files, deleteEntry],
  );
  const retryEntryStage = useCallback(
    async (id: string, mode: "mineru" | "split" | "classify") => {
      const entry = files.find((item) => item.id === id);
      const fileId = entry?.fileInfo?.file_id;
      if (!fileId) return;
      patchEntry(id, {
        uploadState: "polling",
        error: undefined,
      });
      try {
        const result = await retryFile(fileId, { retry_from: mode });
        patchEntry(id, {
          taskId: result.task_id,
          taskStatus: {
            task_id: result.task_id,
            status: "running",
            current_step: mode,
            progress: 0,
          },
        });
        startPolling(id, result.task_id, fileId);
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
  const handleManualStatusChange = useCallback((id: string, status: string) => {
    setManualStatuses((prev) => ({ ...prev, [id]: status }));
  }, []);
  const saveManualStatus = useCallback(
    async (id: string) => {
      const entry = files.find((item) => item.id === id);
      const fileId = entry?.fileInfo?.file_id;
      const status = manualStatuses[id] ?? entry?.fileInfo?.parse_status;
      if (!entry || !fileId || !status) return;

      setSavingStatusIds((prev) => new Set(prev).add(id));
      try {
        const fileInfo = await updateFile(fileId, { parse_status: status });
        if (isLibraryFileStatus(fileInfo.parse_status)) {
          deleteEntry(id);
          setManualStatuses((prev) => {
            const next = { ...prev };
            delete next[id];
            return next;
          });
          toast.success(`已将 ${entry.name} 移到文件库。`);
          return;
        }
        patchEntry(id, {
          fileInfo,
          uploadState:
            entry.uploadState === "approved"
              ? "approved"
              : uploadStateFromParseStatus(fileInfo.parse_status),
          error: undefined,
        });
        setManualStatuses((prev) => {
          const next = { ...prev };
          delete next[id];
          return next;
        });
        toast.success(`已将 ${entry.name} 标记为${parseStatusLabel(status)}。`);
      } catch (err) {
        const error = err as AxiosError<ApiErrorResponse>;
        patchEntry(id, {
          error: error.response?.data?.error?.message || error.message,
        });
      } finally {
        setSavingStatusIds((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
      }
    },
    [deleteEntry, files, manualStatuses, patchEntry],
  );
  const approveAll = () => {
    setFiles((prev) =>
      prev.map((entry) =>
        entry.uploadState === "done"
          ? { ...entry, uploadState: "approved" }
          : entry,
      ),
    );
    toast.success("已一键标记所有解析完成文件，可继续进入草稿审核进行精修。");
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
                if (isLibraryFileStatus(info.parse_status)) {
                  setFiles((prev) => prev.filter((item) => item.id !== entry.id));
                  return;
                }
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
            .then((info) => {
              if (isLibraryFileStatus(info.parse_status)) {
                setFiles((prev) => prev.filter((item) => item.id !== entry.id));
                return;
              }
              patchEntry(entry.id, { fileInfo: info });
            })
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
    <main className="min-h-screen bg-slate-50/50 p-6 relative overflow-hidden">
      {/* Background ambient blobs */}
      <div className="absolute top-[-10%] left-[-10%] w-[40%] h-[40%] rounded-full bg-[var(--color-gemini-blue)] opacity-[0.03] blur-[100px] pointer-events-none" />
      <div className="absolute top-[20%] right-[-5%] w-[30%] h-[40%] rounded-full bg-[var(--color-gemini-purple)] opacity-[0.03] blur-[100px] pointer-events-none" />
      
      <div className="mx-auto max-w-7xl space-y-8 relative z-10">
        <header className="flex flex-wrap items-center justify-between gap-4 py-4">
          <div>
            <h1 className="text-3xl font-bold bg-clip-text text-transparent bg-gradient-to-r from-[var(--color-gemini-blue)] to-[var(--color-gemini-purple)] animate-gradient inline-block">
              题库 MVP
            </h1>
            <p className="mt-2 text-sm font-medium text-slate-500">
              上传试卷或图片，跟踪解析进度，完成后进入审核。
            </p>
          </div>
          <nav className="flex gap-3 text-sm">
            <Link
              href="/questions"
              className="rounded-lg border bg-white px-4 py-2 text-blue-700 hover:bg-blue-50"
            >
              浏览题库
            </Link>
            <Link
              href="/files"
              className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50"
            >
              文件库
            </Link>
            <Link
              href="/review"
              className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50"
            >
              审核页
            </Link>
            <a
              href="#workspace"
              className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50"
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
              className="rounded-lg border bg-white p-4 shadow-sm"
            >
              <p className="text-sm text-slate-500">{label}</p>
              <p className="mt-2 text-2xl font-bold text-slate-900">{value}</p>
            </div>
          ))}
        </section>

        <section className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
          <div className="rounded-3xl border border-slate-100 bg-white p-6 shadow-sm">
            <div
              {...getRootProps()}
              onClick={handleDropzoneClick}
              className={`relative overflow-hidden rounded-2xl cursor-pointer p-12 text-center transition-all duration-300 ease-in-out border-2 ${
                isDragActive 
                  ? "border-[var(--color-gemini-blue)] bg-blue-50/50 scale-[1.02] shadow-[0_0_30px_rgba(66,133,244,0.15)]" 
                  : "border-slate-200 hover:border-[var(--color-gemini-purple)] hover:shadow-[0_8px_30px_rgba(138,43,226,0.08)] hover:-translate-y-1 bg-slate-50/30"
              }`}
            >
              <div className="absolute inset-0 bg-gradient-to-r from-transparent via-[rgba(255,255,255,0.4)] to-transparent pointer-events-none opacity-0 group-hover:animate-gradient" />
              <input
                {...getInputProps({
                  onClick: (event) => event.stopPropagation(),
                })}
                ref={fileInputRef}
              />
              <div className={`mx-auto mb-6 flex h-16 w-16 items-center justify-center rounded-full transition-colors duration-300 ${isDragActive ? 'bg-blue-100 text-blue-600' : 'bg-white shadow-sm text-blue-600'}`}>
                <svg className={`w-8 h-8 ${isDragActive ? 'animate-bounce' : ''}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
                </svg>
              </div>
              <p className="text-xl font-medium text-slate-700">
                拖拽文件/文件夹到此处，或点击选择文件
              </p>
              <p className="mt-3 text-sm font-medium text-slate-400">
                支持 PDF、DOCX、PNG、JPG、WebP，单文件最大 100MB。
              </p>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  openFilePicker();
                }}
                className="rounded-lg border px-4 py-2 text-sm font-medium hover:bg-slate-50"
              >
                选择文件
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  folderInputRef.current?.click();
                }}
                className="rounded-lg border px-4 py-2 text-sm font-medium hover:bg-slate-50"
              >
                选择文件夹
              </button>
              <button
                type="button"
                onClick={uploadAll}
                disabled={
                  !files.some(
                    (f) =>
                      Boolean(f.file) &&
                      (f.uploadState === "idle" || f.uploadState === "error"),
                  )
                }
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40"
              >
                上传待处理
              </button>
              <button
                type="button"
                onClick={approveAll}
                disabled={!files.some((f) => f.uploadState === "done")}
                className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                标记完成
              </button>
              <button
                type="button"
                onClick={() => setFiles([])}
                className="rounded-lg border px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50"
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
              <div className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-700">
                {fileRejections.length} 个文件因类型或大小限制被拒绝。
              </div>
            )}
          </div>

          <aside className="rounded-lg border bg-white p-5 shadow-sm">
            <h2 className="text-lg font-semibold text-slate-900">上传设置</h2>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
              <label className="text-sm text-slate-600">
                学科
                <select
                  value={uploadMeta.subject || ""}
                  onChange={(event) =>
                    updateUploadMeta("subject", event.target.value)
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900"
                >
                  <option value="math">数学</option>
                  <option value="">未设置</option>
                </select>
              </label>
              <label className="text-sm text-slate-600">
                学段
                <select
                  value={uploadMeta.stage || ""}
                  onChange={(event) =>
                    updateUploadMeta("stage", event.target.value)
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900"
                >
                  <option value="high_school">高中</option>
                  <option value="middle_school">初中</option>
                  <option value="">未设置</option>
                </select>
              </label>
              <label className="text-sm text-slate-600">
                年级
                <input
                  value={uploadMeta.grade || ""}
                  onChange={(event) =>
                    updateUploadMeta("grade", event.target.value)
                  }
                  placeholder="例如 10"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
                />
              </label>
              <label className="text-sm text-slate-600">
                授权
                <select
                  value={uploadMeta.license_type || ""}
                  onChange={(event) =>
                    updateUploadMeta("license_type", event.target.value)
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-slate-900"
                >
                  <option value="self">自有</option>
                  <option value="adapted">改编</option>
                  <option value="reference">引用</option>
                  <option value="">未设置</option>
                </select>
              </label>
              <label className="text-sm text-slate-600 sm:col-span-2">
                来源
                <input
                  value={uploadMeta.source_name || ""}
                  onChange={(event) =>
                    updateUploadMeta("source_name", event.target.value)
                  }
                  placeholder="试卷、讲义或资料名称"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
                />
              </label>
              <label className="text-sm text-slate-600">
                年份
                <input
                  value={uploadMeta.source_year || ""}
                  onChange={(event) =>
                    updateUploadMeta("source_year", event.target.value)
                  }
                  inputMode="numeric"
                  placeholder="例如 2026"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
                />
              </label>
              <label className="text-sm text-slate-600">
                地区
                <input
                  value={uploadMeta.source_region || ""}
                  onChange={(event) =>
                    updateUploadMeta("source_region", event.target.value)
                  }
                  placeholder="例如 上海"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-slate-900"
                />
              </label>
            </div>
          </aside>
        </section>

        {files.length > 0 && (
          <section
            id="workspace"
            className="rounded-lg border bg-white p-5 shadow-sm"
          >
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold text-slate-900">
                  导入工作台
                </h2>
                <p className="mt-1 text-sm text-slate-500">
                  已上传文件会保留审核入口；需要时可人工校正文件状态。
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
              onArchive={archiveEntry}
              onRetryStage={retryEntryStage}
              manualStatuses={manualStatuses}
              savingStatusIds={savingStatusIds}
              onManualStatusChange={handleManualStatusChange}
              onSaveManualStatus={saveManualStatus}
            />
          </section>
        )}
      </div>
    </main>
  );
}
