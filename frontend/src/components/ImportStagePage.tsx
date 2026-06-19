"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import Link from "next/link";
import { toast } from "sonner";
import type { AxiosError } from "axios";
import {
  cancelFile,
  clearAllFiles,
  listFiles,
  pauseFileStage,
  retryFile,
  uploadFile,
  type FileInfo,
} from "@/lib/api";
import { IMPORT_STEP_META, IMPORT_STEP_ORDER, type ImportStep } from "@/lib/import-stages";
import { StageFileCard } from "@/components/StageFileCard";
import { useDropzone } from "react-dropzone";
import {
  ACCEPTED_DROPZONE_TYPES,
  ACCEPTED_EXTENSIONS,
  MAX_IMPORT_FILE_SIZE,
  formatFileSize,
  getImportFilesFromEvent,
  isSupportedImportFile,
  pathForFile,
} from "@/lib/import-workspace";

type ApiErrorResponse = { error?: { message?: string } };
type PendingImportFile = {
  id: string;
  file: File;
  path: string;
  size: number;
};

function getApiErrorMessage(err: unknown, fallback: string) {
  const error = err as AxiosError<ApiErrorResponse>;
  return error.response?.data?.error?.message || error.message || fallback;
}

function getStepStatus(file: FileInfo, step: ImportStep) {
  return file.latest_task?.steps?.find((item) => item.step === step)?.status;
}

function isImportComplete(file: FileInfo) {
  return (
    file.parse_status === "review_pending" ||
    file.parse_status === "published" ||
    file.parse_status === "archived" ||
    (file.error?.code === "CANCELED" && file.parse_status === "failed")
  );
}

function hasMineruArtifacts(file: FileInfo) {
  return getStepStatus(file, "mineru") === "succeeded" || Boolean(file.total_pages);
}

function hasSplitArtifacts(file: FileInfo) {
  return getStepStatus(file, "split") === "succeeded" || file.draft_count > 0;
}

function shouldShowInMineruStage(file: FileInfo) {
  if (isImportComplete(file)) return false;
  if (hasMineruArtifacts(file) || hasSplitArtifacts(file)) return false;
  return (
    file.parse_status === "uploaded" ||
    file.parse_status === "preprocessing" ||
    file.parse_status === "parsing" ||
    file.parse_status === "normalizing" ||
    file.error?.code === "MINERU_FAILED" ||
    file.error?.code === "PIPELINE_ERROR" ||
    file.error?.code === "TASK_DISPATCH_FAILED"
  );
}

function shouldShowInSplitStage(file: FileInfo) {
  if (isImportComplete(file) || hasSplitArtifacts(file)) return false;
  return (
    hasMineruArtifacts(file) ||
    file.parse_status === "normalizing" ||
    file.error?.code === "LLM_SPLIT_FAILED"
  );
}

function shouldShowInClassifyStage(file: FileInfo) {
  if (isImportComplete(file)) return false;
  return hasSplitArtifacts(file) || file.parse_status === "classifying";
}

function filesFromInput(input: HTMLInputElement) {
  return Array.from(input.files || []).filter(isSupportedImportFile);
}

export function ImportStagePage({ step }: { step: ImportStep }) {
  const meta = IMPORT_STEP_META[step];
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [pendingFiles, setPendingFiles] = useState<PendingImportFile[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyRunIds, setBusyRunIds] = useState<Set<string>>(new Set());
  const [busyPauseIds, setBusyPauseIds] = useState<Set<string>>(new Set());
  const [busyCancelIds, setBusyCancelIds] = useState<Set<string>>(new Set());
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const [clearingAll, setClearingAll] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listFiles({ status: "", page_size: 100 });
      setFiles(
        res.items.filter((file) => {
          if (step === "mineru") return shouldShowInMineruStage(file);
          if (step === "split") return shouldShowInSplitStage(file);
          return shouldShowInClassifyStage(file);
        }),
      );
    } catch (err) {
      toast.error(getApiErrorMessage(err, "加载阶段文件失败"));
    } finally {
      setLoading(false);
    }
  }, [step]);

  const nav = useMemo(
    () =>
      IMPORT_STEP_ORDER.map((item) => ({
        ...IMPORT_STEP_META[item],
        active: item === step,
      })),
    [step],
  );

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void load();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const queueAcceptedFiles = useCallback((acceptedFiles: File[]) => {
    if (step !== "mineru" || acceptedFiles.length === 0) return;
    const supportedFiles = acceptedFiles.filter(isSupportedImportFile);
    if (supportedFiles.length === 0) {
      toast.error("没有可导入的受支持文件。");
      return;
    }

    setPendingFiles((prev) => {
      const seen = new Set(prev.map((item) => item.id));
      const additions = supportedFiles
        .map((file) => {
          const path = pathForFile(file);
          return {
            id: `${path}-${file.size}-${file.lastModified}`,
            file,
            path,
            size: file.size,
          };
        })
        .filter((item) => !seen.has(item.id));
      return [...prev, ...additions];
    });
  }, [step]);

  const uploadPendingFiles = useCallback(async () => {
    if (step !== "mineru" || pendingFiles.length === 0) return;

    setUploading(true);
    const uploadedIds = new Set<string>();
    try {
      for (const item of pendingFiles) {
        await uploadFile(item.file, {
          subject: "math",
          stage: "high_school",
          license_type: "self",
        });
        uploadedIds.add(item.id);
      }
      setPendingFiles((prev) => prev.filter((item) => !uploadedIds.has(item.id)));
      toast.success(`已加入 ${uploadedIds.size} 个文件，开始 MinerU 解析`);
      void load();
    } catch (err) {
      if (uploadedIds.size > 0) {
        setPendingFiles((prev) => prev.filter((item) => !uploadedIds.has(item.id)));
      }
      toast.error(getApiErrorMessage(err, "上传文件失败"));
    } finally {
      setUploading(false);
    }
  }, [load, pendingFiles, step]);

  const onDrop = useCallback(
    async (acceptedFiles: File[]) => {
      queueAcceptedFiles(acceptedFiles);
    },
    [queueAcceptedFiles],
  );

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    getFilesFromEvent: getImportFilesFromEvent,
    accept: ACCEPTED_DROPZONE_TYPES,
    maxSize: MAX_IMPORT_FILE_SIZE,
    noKeyboard: true,
    noClick: true,
  });

  const clearPendingFiles = useCallback(() => {
    setPendingFiles([]);
    if (fileInputRef.current) {
      fileInputRef.current.value = "";
    }
    if (folderInputRef.current) {
      folderInputRef.current.value = "";
    }
  }, []);

  const handleFileSelection = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const selectedFiles = filesFromInput(event.currentTarget);
      queueAcceptedFiles(selectedFiles);
    },
    [queueAcceptedFiles],
  );

  useEffect(() => {
    if (step !== "mineru") return;
    const timer = window.setInterval(() => {
      const input = fileInputRef.current;
      if (input?.files?.length) {
        queueAcceptedFiles(filesFromInput(input));
      }
    }, 250);
    return () => window.clearInterval(timer);
  }, [queueAcceptedFiles, step]);

  const handleFolderSelection = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const selectedFiles = filesFromInput(event.currentTarget);
      queueAcceptedFiles(selectedFiles);
      event.currentTarget.value = "";
    },
    [queueAcceptedFiles],
  );

  const handleRun = useCallback(
    async (file: FileInfo) => {
      setBusyRunIds((prev) => new Set(prev).add(file.file_id));
      try {
        await retryFile(file.file_id, {
          retry_from: meta.retryFrom,
          target_step: meta.targetStep,
        });
        toast.success(`已启动${meta.label}`);
        void load();
      } catch (err) {
        toast.error(getApiErrorMessage(err, `启动${meta.label}失败`));
      } finally {
        setBusyRunIds((prev) => {
          const next = new Set(prev);
          next.delete(file.file_id);
          return next;
        });
      }
    },
    [load, meta.label, meta.retryFrom, meta.targetStep],
  );

  const handlePause = useCallback(
    async (file: FileInfo) => {
      setBusyPauseIds((prev) => new Set(prev).add(file.file_id));
      try {
        await pauseFileStage(file.file_id);
        toast.success("阶段已暂停");
        void load();
      } catch (err) {
        toast.error(getApiErrorMessage(err, "暂停阶段失败"));
      } finally {
        setBusyPauseIds((prev) => {
          const next = new Set(prev);
          next.delete(file.file_id);
          return next;
        });
      }
    },
    [load],
  );

  const handleCancelImport = useCallback(
    async (file: FileInfo) => {
      setBusyCancelIds((prev) => new Set(prev).add(file.file_id));
      try {
        await cancelFile(file.file_id);
        toast.success("导入已取消");
        void load();
      } catch (err) {
        toast.error(getApiErrorMessage(err, "取消导入失败"));
      } finally {
        setBusyCancelIds((prev) => {
          const next = new Set(prev);
          next.delete(file.file_id);
          return next;
        });
      }
    },
    [load],
  );

  const handleClearAll = useCallback(async () => {
    if (!window.confirm("确定要取消当前所有正在导入的任务并清理临时文件吗？此操作不可逆。")) {
      return;
    }
    setClearingAll(true);
    try {
      await clearAllFiles();
      toast.success("已清空所有导入任务");
      void load();
    } catch (err) {
      toast.error(getApiErrorMessage(err, "清空导入任务失败"));
    } finally {
      setClearingAll(false);
    }
  }, [load]);

  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold text-slate-900">导入中心</h1>
            <p className="mt-2 text-sm text-slate-500">{meta.description}</p>
          </div>
          <nav className="flex flex-wrap gap-3 text-sm">
            {files.length > 0 && (
              <button
                type="button"
                onClick={handleClearAll}
                disabled={clearingAll}
                className="rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-red-700 hover:bg-red-100 disabled:opacity-40"
              >
                {clearingAll ? "清空中..." : "清空所有任务"}
              </button>
            )}
            <Link href="/review" className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">
              审核区
            </Link>
            <Link href="/files" className="rounded-lg border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">
              文件库
            </Link>
          </nav>
        </header>

        <section className="grid gap-3 md:grid-cols-3">
          {nav.map((item) => (
            <Link
              key={item.route}
              href={item.route}
              className={`rounded-xl border px-4 py-4 ${
                item.active
                  ? "border-blue-600 bg-blue-50 text-blue-800"
                  : "bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              <p className="text-sm font-semibold">{item.label}</p>
              <p className="mt-1 text-xs opacity-80">{item.description}</p>
            </Link>
          ))}
        </section>

        {step === "mineru" && (
          <section className="rounded-2xl border bg-white p-6 shadow-sm">
            <div
              {...getRootProps()}
              data-testid="import-dropzone"
              onClick={() => fileInputRef.current?.click()}
              className={`rounded-2xl border-2 border-dashed p-8 text-center transition ${
                isDragActive ? "border-blue-500 bg-blue-50" : "border-slate-200 bg-slate-50"
              }`}
            >
              <input {...getInputProps({ className: "hidden" })} />
              <p className="text-lg font-medium text-slate-800">
                拖拽文件到这里，或点击选择文件
              </p>
              <p className="mt-2 text-sm text-slate-500">
                上传后默认只执行 MinerU 解析，不会自动切题。
              </p>
            </div>
            <div className="mt-4 flex flex-wrap gap-3">
              <span
                role="button"
                aria-label="选择文件"
                tabIndex={uploading ? -1 : 0}
                aria-disabled={uploading}
                className="relative inline-flex cursor-pointer overflow-hidden rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 aria-disabled:pointer-events-none aria-disabled:opacity-40"
              >
                <span>{uploading ? "上传中" : "选择文件"}</span>
                <input
                  ref={fileInputRef}
                  data-testid="file-input"
                  type="file"
                  multiple
                  accept={ACCEPTED_EXTENSIONS.join(",")}
                  disabled={uploading}
                  tabIndex={-1}
                  aria-hidden="true"
                  className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                  onChange={(event) => {
                    handleFileSelection(event);
                  }}
                />
              </span>
              <span
                role="button"
                aria-label="选择文件夹"
                tabIndex={uploading ? -1 : 0}
                aria-disabled={uploading}
                className="relative inline-flex cursor-pointer overflow-hidden rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 aria-disabled:pointer-events-none aria-disabled:opacity-40"
              >
                <span>{uploading ? "上传中" : "选择文件夹"}</span>
                <input
                  ref={folderInputRef}
                  data-testid="folder-input"
                  type="file"
                  multiple
                  disabled={uploading}
                  tabIndex={-1}
                  aria-hidden="true"
                  className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                  {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
                  onChange={(event) => {
                    handleFolderSelection(event);
                  }}
                />
              </span>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  void uploadPendingFiles();
                }}
                disabled={uploading || pendingFiles.length === 0}
                className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                {uploading ? "上传中" : "上传待处理"}
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  clearPendingFiles();
                }}
                disabled={uploading || pendingFiles.length === 0}
                data-testid="clear-pending-files"
                className="rounded-lg border border-red-200 bg-white px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50 disabled:opacity-40"
              >
                清空
              </button>
            </div>
            <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50 p-4">
              <div className="flex items-center justify-between gap-3">
                <p className="text-sm font-medium text-slate-700">
                  待上传队列 {pendingFiles.length} 个文件
                </p>
                <p className="text-xs text-slate-500">
                  选择后可继续追加，点击“上传待处理”统一提交。
                </p>
              </div>
              {pendingFiles.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">当前还没有待上传文件。</p>
              ) : (
                <div className="mt-3 max-h-56 space-y-2 overflow-y-auto">
                  {pendingFiles.map((item) => (
                    <div
                      key={item.id}
                      className="flex items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm"
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium text-slate-800">{item.path}</p>
                        <p className="text-xs text-slate-500">{formatFileSize(item.size)}</p>
                      </div>
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          setPendingFiles((prev) => prev.filter((pending) => pending.id !== item.id));
                        }}
                        disabled={uploading}
                        className="rounded-lg border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                      >
                        移除
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        )}

        {loading ? (
          <section className="rounded-2xl border bg-white p-8 text-sm text-slate-500 shadow-sm">
            正在加载阶段文件...
          </section>
        ) : files.length === 0 ? (
          <section className="rounded-2xl border bg-white p-8 text-sm text-slate-500 shadow-sm">
            当前阶段没有可处理文件。
          </section>
        ) : (
          <section className="space-y-4">
            {files.map((file) => (
              <StageFileCard
                key={file.file_id}
                file={file}
                step={step}
                onRun={handleRun}
                onPause={handlePause}
                onCancelImport={handleCancelImport}
                running={busyRunIds.has(file.file_id)}
                pausing={busyPauseIds.has(file.file_id)}
                canceling={busyCancelIds.has(file.file_id)}
              />
            ))}
          </section>
        )}
      </div>
    </main>
  );
}
