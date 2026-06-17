"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import Link from "next/link";
import { toast } from "sonner";
import type { AxiosError } from "axios";
import {
  cancelFile,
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
  MAX_IMPORT_FILE_SIZE,
  getImportFilesFromEvent,
  isSupportedImportFile,
} from "@/lib/import-workspace";

type ApiErrorResponse = { error?: { message?: string } };

function getApiErrorMessage(err: unknown, fallback: string) {
  const error = err as AxiosError<ApiErrorResponse>;
  return error.response?.data?.error?.message || error.message || fallback;
}

function getStepStatus(file: FileInfo, step: ImportStep) {
  return file.latest_task?.steps?.find((item) => item.step === step)?.status;
}

function isFinalizedFile(file: FileInfo) {
  return file.parse_status === "published" || file.parse_status === "archived";
}

export function ImportStagePage({ step }: { step: ImportStep }) {
  const meta = IMPORT_STEP_META[step];
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyRunIds, setBusyRunIds] = useState<Set<string>>(new Set());
  const [busyPauseIds, setBusyPauseIds] = useState<Set<string>>(new Set());
  const [busyCancelIds, setBusyCancelIds] = useState<Set<string>>(new Set());
  const [uploading, setUploading] = useState(false);
  const folderInputRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await listFiles({ status: "", page_size: 100 });
      setFiles(
        res.items.filter((file) => {
          if (isFinalizedFile(file)) return false;
          if (step === "mineru") return true;
          const mineruDone = getStepStatus(file, "mineru") === "succeeded";
          const splitDone = getStepStatus(file, "split") === "succeeded";
          const classifyDone = getStepStatus(file, "classify") === "succeeded";
          if (step === "split") {
            return mineruDone && !classifyDone;
          }
          return splitDone;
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

  const uploadAcceptedFiles = useCallback(
    async (acceptedFiles: File[]) => {
      if (step !== "mineru" || acceptedFiles.length === 0) return;
      const supportedFiles = acceptedFiles.filter(isSupportedImportFile);
      if (supportedFiles.length === 0) {
        toast.error("没有可导入的受支持文件。");
        return;
      }

      setUploading(true);
      try {
        for (const file of supportedFiles) {
          await uploadFile(file, {
            subject: "math",
            stage: "high_school",
            license_type: "self",
          });
        }
        toast.success(`已加入 ${supportedFiles.length} 个文件，开始 MinerU 解析`);
        void load();
      } catch (err) {
        toast.error(getApiErrorMessage(err, "上传文件失败"));
      } finally {
        setUploading(false);
      }
    },
    [load, step],
  );

  const onDrop = useCallback(
    async (acceptedFiles: File[]) => {
      await uploadAcceptedFiles(acceptedFiles);
    },
    [uploadAcceptedFiles],
  );

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    onDrop,
    getFilesFromEvent: getImportFilesFromEvent,
    accept: ACCEPTED_DROPZONE_TYPES,
    maxSize: MAX_IMPORT_FILE_SIZE,
    noKeyboard: true,
    noClick: true,
  });

  const handleFolderSelection = useCallback(
    async (event: ChangeEvent<HTMLInputElement>) => {
      const selectedFiles = await getImportFilesFromEvent(event);
      await uploadAcceptedFiles(selectedFiles);
      event.target.value = "";
    },
    [uploadAcceptedFiles],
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

  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold text-slate-900">导入中心</h1>
            <p className="mt-2 text-sm text-slate-500">{meta.description}</p>
          </div>
          <nav className="flex flex-wrap gap-3 text-sm">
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
              onClick={() => open()}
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
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  open();
                }}
                disabled={uploading}
                className="mt-4 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40"
              >
                {uploading ? "上传中" : "选择文件"}
              </button>
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  folderInputRef.current?.click();
                }}
                disabled={uploading}
                className="ml-3 mt-4 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
              >
                {uploading ? "上传中" : "选择文件夹"}
              </button>
              <input
                ref={folderInputRef}
                type="file"
                multiple
                className="hidden"
                {...({ webkitdirectory: "", directory: "" } as Record<string, string>)}
                onChange={(event) => {
                  void handleFolderSelection(event);
                }}
              />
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
