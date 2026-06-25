"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import Link from "next/link";
import { toast } from "sonner";
import type { AxiosError } from "axios";
import { FolderOpen, Pause, Play, RefreshCw, Upload, XCircle } from "lucide-react";
import {
  cancelFile,
  cancelFilesBulk,
  getImportBatchFiles,
  listFiles,
  listImportBatches,
  pauseFileStage,
  pauseFilesBulk,
  retryFile,
  retryFilesBulk,
  uploadFile,
  type FileBulkActionResponse,
  type FileInfo,
  type ImportBatchSummary,
} from "@/lib/api";
import { IMPORT_STEP_META, IMPORT_STEP_ORDER, type ImportStep } from "@/lib/import-stages";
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

type BatchChoice = "all" | string;
type RefreshOptions = { silent?: boolean };

const ACTIVE_TASK_STATUSES = new Set(["queued", "running"]);
const ACTIVE_STEP_STATUSES = new Set(["queued", "running"]);

/**
 * 从接口异常中提取可展示错误信息。
 *
 * 参数:
 * err: 捕获到的异常对象。
 * fallback: 没有后端消息时使用的兜底文案。
 *
 * 返回:
 * 优先使用后端业务错误，其次使用异常消息，最后使用兜底文案。
 */
function getApiErrorMessage(err: unknown, fallback: string) {
  const error = err as AxiosError<ApiErrorResponse>;
  return error.response?.data?.error?.message || error.message || fallback;
}

/**
 * 读取文件在指定导入阶段的状态。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * 阶段状态；没有阶段记录时为 undefined。
 */
function getStepStatus(file: FileInfo, step: ImportStep) {
  return file.latest_task?.steps?.find((item) => item.step === step)?.status;
}

/**
 * 读取文件在指定导入阶段的进度百分比。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * 0 到 100 的整数进度。
 */
function getStepProgress(file: FileInfo, step: ImportStep) {
  const entry = file.latest_task?.steps?.find((item) => item.step === step);
  return Math.round((entry?.progress ?? 0) * 100);
}

/**
 * 把任务或阶段状态转换为中文标签。
 *
 * 参数:
 * value: 后端返回的状态值。
 *
 * 返回:
 * 前端展示用中文状态。
 */
function statusLabel(value?: string | null) {
  if (value === "queued") return "排队中";
  if (value === "running") return "进行中";
  if (value === "succeeded") return "已完成";
  if (value === "failed") return "失败";
  if (value === "canceled") return "已暂停";
  if (value === "pending") return "待处理";
  if (value === "review_pending") return "待审核";
  if (value === "published") return "已发布";
  if (value === "archived") return "已归档";
  return "待处理";
}

/**
 * 把文件解析状态转换为中文标签。
 *
 * 参数:
 * value: 文件 parse_status 值。
 *
 * 返回:
 * 前端展示用中文状态。
 */
function parseStatusLabel(value: string) {
  const map: Record<string, string> = {
    uploaded: "已上传",
    preprocessing: "预处理",
    parsing: "解析中",
    normalizing: "整理中",
    splitting: "切题中",
    classifying: "分类中",
    review_pending: "待审核",
    published: "已发布",
    failed: "失败",
    archived: "已归档",
  };
  return map[value] || value;
}

/**
 * 判断文件是否已经离开三阶段导入流程。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示文件已进入审核、发布、归档或取消终态。
 */
function isImportComplete(file: FileInfo) {
  return (
    file.parse_status === "review_pending" ||
    file.parse_status === "published" ||
    file.parse_status === "archived" ||
    (file.error?.code === "CANCELED" && file.parse_status === "failed")
  );
}

/**
 * 判断文件是否已经产生 MinerU 解析产物。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示阶段成功或已有页数。
 */
function hasMineruArtifacts(file: FileInfo) {
  return getStepStatus(file, "mineru") === "succeeded" || Boolean(file.total_pages);
}

/**
 * 判断文件是否已经产生切题草稿。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示切题阶段成功或已有草稿数量。
 */
function hasSplitArtifacts(file: FileInfo) {
  return getStepStatus(file, "split") === "succeeded" || file.draft_count > 0;
}

/**
 * 从文件解析状态推断当前导入阶段。
 *
 * 参数:
 * value: 文件 parse_status 值。
 *
 * 返回:
 * 对应导入阶段；终态或未知状态返回 null。
 */
function stepFromParseStatus(value: string): ImportStep | null {
  if (value === "preprocessing" || value === "parsing" || value === "normalizing") {
    return "mineru";
  }
  if (value === "splitting") return "split";
  if (value === "classifying") return "classify";
  return null;
}

/**
 * 判断文件在指定阶段是否正在排队或运行。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * True 表示总任务和阶段状态都处于活跃状态。
 */
function isStageActive(file: FileInfo, step: ImportStep) {
  const taskStatus = file.latest_task?.status || "";
  const stepStatus = getStepStatus(file, step) || "";
  if (!ACTIVE_TASK_STATUSES.has(taskStatus) || !ACTIVE_STEP_STATUSES.has(stepStatus)) {
    return false;
  }
  return file.latest_task?.current_step === step || stepFromParseStatus(file.parse_status) === step;
}

/**
 * 判断文件是否暂停在当前阶段。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * True 表示文件错误码为暂停且阶段状态为 canceled。
 */
function isPausedAtCurrentStep(file: FileInfo, step: ImportStep) {
  return file.error?.code === "PAUSED" && getStepStatus(file, step) === "canceled";
}

/**
 * 判断当前阶段是否可以运行或重试。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * True 表示阶段未运行中且尚未成功。
 */
function canRunCurrentStep(file: FileInfo, step: ImportStep) {
  if (isStageActive(file, step)) return false;
  return getStepStatus(file, step) !== "succeeded";
}

/**
 * 判断当前阶段是否可以暂停。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * True 表示该阶段正在活跃执行。
 */
function canPauseCurrentStep(file: FileInfo, step: ImportStep) {
  return isStageActive(file, step);
}

/**
 * 获取当前阶段用于展示的状态。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * 兼容暂停、失败、成功和待处理的展示状态。
 */
function getDisplayStepStatus(file: FileInfo, step: ImportStep) {
  const stepStatus = getStepStatus(file, step);
  if (isStageActive(file, step)) return stepStatus || "running";
  if (isPausedAtCurrentStep(file, step)) return "canceled";
  if (stepStatus === "failed" || stepStatus === "succeeded") return stepStatus;
  return "pending";
}

/**
 * 判断文件是否应展示在 MinerU 解析阶段。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示文件还没有解析产物，需要停留在第一阶段。
 */
function shouldShowInMineruStage(file: FileInfo) {
  // MinerU 阶段只展示还没有解析产物的文件；已经有页数或草稿的文件交给后续阶段承接。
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

/**
 * 判断文件是否应展示在切题阶段。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示已有解析产物但还没有草稿。
 */
function shouldShowInSplitStage(file: FileInfo) {
  // 切题阶段要求已有 MinerU 产物，但不能已经生成草稿。
  if (isImportComplete(file) || hasSplitArtifacts(file)) return false;
  return (
    hasMineruArtifacts(file) ||
    file.parse_status === "normalizing" ||
    file.error?.code === "LLM_SPLIT_FAILED"
  );
}

/**
 * 判断文件是否应展示在分类阶段。
 *
 * 参数:
 * file: 文件信息。
 *
 * 返回:
 * True 表示已有草稿但尚未进入审核或入库终态。
 */
function shouldShowInClassifyStage(file: FileInfo) {
  // 分类阶段处理“已有草稿但尚未进入审核/入库终态”的文件。
  if (isImportComplete(file)) return false;
  return hasSplitArtifacts(file) || file.parse_status === "classifying";
}

/**
 * 从文件输入框中提取可导入文件。
 *
 * 参数:
 * input: 文件选择输入框。
 *
 * 返回:
 * 经过导入白名单过滤的文件列表。
 */
function filesFromInput(input: HTMLInputElement) {
  return Array.from(input.files || []).filter(isSupportedImportFile);
}

/**
 * 计算当前批次或全部批次的汇总数量。
 *
 * 参数:
 * batch: 当前选中的批次；为空时汇总所有批次。
 * batches: 可选批次列表。
 *
 * 返回:
 * 用于顶部统计栏展示的批次汇总对象。
 */
function batchTotals(batch: ImportBatchSummary | null, batches: ImportBatchSummary[]) {
  if (batch) return batch;
  return batches.reduce(
    (acc, item) => ({
      ...acc,
      total_count: acc.total_count + item.total_count,
      uploaded_count: acc.uploaded_count + item.uploaded_count,
      running_count: acc.running_count + item.running_count,
      failed_count: acc.failed_count + item.failed_count,
      paused_count: acc.paused_count + item.paused_count,
      canceled_count: acc.canceled_count + item.canceled_count,
      review_pending_count: acc.review_pending_count + item.review_pending_count,
      published_count: acc.published_count + item.published_count,
      archived_count: acc.archived_count + item.archived_count,
    }),
    {
      batch_id: "all",
      name: "全部批次",
      total_count: 0,
      uploaded_count: 0,
      running_count: 0,
      failed_count: 0,
      paused_count: 0,
      canceled_count: 0,
      review_pending_count: 0,
      published_count: 0,
      archived_count: 0,
      created_at: "",
      updated_at: "",
    },
  );
}

/**
 * 渲染三阶段导入页面。
 *
 * 参数:
 * step: 当前页面对应的导入阶段。
 *
 * 返回:
 * 文件上传、批次筛选、阶段运行、暂停和取消操作界面。
 */
export function ImportStagePage({ step }: { step: ImportStep }) {
  const meta = IMPORT_STEP_META[step];
  const [files, setFiles] = useState<FileInfo[]>([]);
  const [batches, setBatches] = useState<ImportBatchSummary[]>([]);
  const [selectedBatchId, setSelectedBatchId] = useState<BatchChoice>("all");
  const [batchName, setBatchNameValue] = useState(() => {
    const now = new Date();
    const date = now.toISOString().slice(0, 10);
    return `${date} 讲义导入`;
  });
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [pendingFiles, setPendingFiles] = useState<PendingImportFile[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyRunIds, setBusyRunIds] = useState<Set<string>>(new Set());
  const [busyPauseIds, setBusyPauseIds] = useState<Set<string>>(new Set());
  const [busyCancelIds, setBusyCancelIds] = useState<Set<string>>(new Set());
  const [bulkAction, setBulkAction] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const folderInputRef = useRef<HTMLInputElement | null>(null);
  const batchNameInputRef = useRef<HTMLInputElement | null>(null);
  const initializedBatchRef = useRef(false);
  const refreshingRef = useRef(false);
  const batchNameRef = useRef(batchName);
  const setBatchName = useCallback((value: string) => {
    batchNameRef.current = value;
    if (batchNameInputRef.current && batchNameInputRef.current.value !== value) {
      batchNameInputRef.current.value = value;
    }
    setBatchNameValue(value);
  }, []);

  const selectedBatch = useMemo(
    () => batches.find((item) => item.batch_id === selectedBatchId) || null,
    [batches, selectedBatchId],
  );
  const totals = useMemo(() => batchTotals(selectedBatch, batches), [batches, selectedBatch]);
  const visibleFileIds = useMemo(() => files.map((file) => file.file_id), [files]);
  const selectedVisibleIds = useMemo(
    () => visibleFileIds.filter((fileId) => selectedIds.has(fileId)),
    [selectedIds, visibleFileIds],
  );
  const runnableVisibleIds = useMemo(
    () => files.filter((file) => canRunCurrentStep(file, step)).map((file) => file.file_id),
    [files, step],
  );
  const pausableVisibleIds = useMemo(
    () => files.filter((file) => canPauseCurrentStep(file, step)).map((file) => file.file_id),
    [files, step],
  );
  const pausedStageFileIds = useMemo(
    () => files.filter((file) => isPausedAtCurrentStep(file, step)).map((file) => file.file_id),
    [files, step],
  );
  const selectedRunnableIds = useMemo(
    () => runnableVisibleIds.filter((fileId) => selectedIds.has(fileId)),
    [runnableVisibleIds, selectedIds],
  );
  const selectedPausableIds = useMemo(
    () => pausableVisibleIds.filter((fileId) => selectedIds.has(fileId)),
    [pausableVisibleIds, selectedIds],
  );
  const allVisibleSelected = files.length > 0 && selectedVisibleIds.length === files.length;
  const shouldAutoRefresh = useMemo(
    // 只有存在运行中任务时才自动轮询，避免导入中心空闲时持续请求后端。
    () => totals.running_count > 0 || files.some((file) => isStageActive(file, step)),
    [files, step, totals.running_count],
  );

  const loadFilesForBatch = useCallback(async (batchId: BatchChoice) => {
    const res =
      batchId === "all"
        ? await listFiles({ status: "", page_size: 100 })
        : await getImportBatchFiles(batchId, { page_size: 100 });
    setFiles(
      res.items.filter((file) => {
        if (step === "mineru") return shouldShowInMineruStage(file);
        if (step === "split") return shouldShowInSplitStage(file);
        return shouldShowInClassifyStage(file);
      }),
    );
  }, [step]);

  const refresh = useCallback(async (batchOverride?: BatchChoice, options: RefreshOptions = {}) => {
    if (refreshingRef.current && options.silent) return;
    refreshingRef.current = true;
    if (!options.silent) setLoading(true);
    try {
      const items = await listImportBatches();
      setBatches(items);

      let batchToLoad = batchOverride || selectedBatchId;
      if (!initializedBatchRef.current) {
        initializedBatchRef.current = true;
        if (items[0]) {
          batchToLoad = items[0].batch_id;
          setSelectedBatchId(items[0].batch_id);
          setBatchName(items[0].name);
        }
      }

      await loadFilesForBatch(batchToLoad);
    } catch (err) {
      toast.error(getApiErrorMessage(err, "加载导入批次失败"));
    } finally {
      refreshingRef.current = false;
      if (!options.silent) setLoading(false);
    }
  }, [loadFilesForBatch, selectedBatchId, setBatchName]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void refresh();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [refresh]);

  useEffect(() => {
    if (!shouldAutoRefresh) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "hidden") return;
      void refresh(undefined, { silent: true });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [refresh, shouldAutoRefresh]);

  const nav = useMemo(
    () =>
      IMPORT_STEP_ORDER.map((item) => ({
        ...IMPORT_STEP_META[item],
        active: item === step,
      })),
    [step],
  );

  const queueAcceptedFiles = useCallback((acceptedFiles: File[]) => {
    // 上传入口只开放在 MinerU 阶段；后续阶段只能基于已有文件继续执行。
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
    let nextBatchId: string | null = selectedBatchId === "all" ? null : selectedBatchId;
    const uploadBatchName = (
      batchNameInputRef.current?.value ||
      batchNameRef.current
    ).trim();
    try {
      for (const item of pendingFiles) {
        // 第一个文件创建/确定批次，后续文件复用同一个 batch_id，保证一次上传队列归档到同一批次。
        const response = await uploadFile(item.file, {
          subject: "math",
          stage: "high_school",
          license_type: "self",
          batch_id: nextBatchId || undefined,
          batch_name: nextBatchId ? undefined : uploadBatchName,
        });
        if (response.batch_id && !nextBatchId) {
          nextBatchId = response.batch_id;
        }
        uploadedIds.add(item.id);
      }
      if (nextBatchId) {
        setSelectedBatchId(nextBatchId);
      }
      setPendingFiles((prev) => prev.filter((item) => !uploadedIds.has(item.id)));
      toast.success(`已加入 ${uploadedIds.size} 个文件到导入批次`);
      await refresh(nextBatchId || selectedBatchId);
    } catch (err) {
      if (uploadedIds.size > 0) {
        setPendingFiles((prev) => prev.filter((item) => !uploadedIds.has(item.id)));
      }
      toast.error(getApiErrorMessage(err, "上传文件失败"));
      await refresh();
    } finally {
      setUploading(false);
    }
  }, [pendingFiles, refresh, selectedBatchId, step]);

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
    if (fileInputRef.current) fileInputRef.current.value = "";
    if (folderInputRef.current) folderInputRef.current.value = "";
  }, []);

  const handleFileSelection = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      queueAcceptedFiles(filesFromInput(event.currentTarget));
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
      queueAcceptedFiles(filesFromInput(event.currentTarget));
      event.currentTarget.value = "";
    },
    [queueAcceptedFiles],
  );

  const handleBatchChange = useCallback((event: ChangeEvent<HTMLSelectElement>) => {
    const value = event.currentTarget.value as BatchChoice;
    setSelectedBatchId(value);
    const batch = batches.find((item) => item.batch_id === value);
    if (batch) setBatchName(batch.name);
    setSelectedIds(new Set());
  }, [batches, setBatchName]);

  const toggleAllVisible = useCallback(() => {
    setSelectedIds((prev) => {
      if (allVisibleSelected) {
        return new Set(Array.from(prev).filter((fileId) => !visibleFileIds.includes(fileId)));
      }
      return new Set([...Array.from(prev), ...visibleFileIds]);
    });
  }, [allVisibleSelected, visibleFileIds]);

  const toggleSelected = useCallback((fileId: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(fileId)) next.delete(fileId);
      else next.add(fileId);
      return next;
    });
  }, []);

  const summarizeBulk = useCallback((result: FileBulkActionResponse, successText: string) => {
    if (result.failed_count > 0) {
      toast.warning(`${successText}：成功 ${result.success_count} 个，失败 ${result.failed_count} 个`);
      return;
    }
    toast.success(`${successText}：${result.success_count} 个文件`);
  }, []);

  const runBulkForSelected = useCallback(async () => {
    if (selectedRunnableIds.length === 0) return;
    setBulkAction("run-selected");
    try {
      // “运行选中”本质是按当前阶段发起断点重试，而不是重新上传文件。
      const result = await retryFilesBulk({
        file_ids: selectedRunnableIds,
        retry_from: meta.retryFrom,
        target_step: meta.targetStep,
      });
      summarizeBulk(result, `已启动${meta.label}`);
      await refresh();
    } catch (err) {
      toast.error(getApiErrorMessage(err, `批量启动${meta.label}失败`));
    } finally {
      setBulkAction(null);
    }
  }, [meta.label, meta.retryFrom, meta.targetStep, refresh, selectedRunnableIds, summarizeBulk]);

  const runCurrentBatch = useCallback(async () => {
    if (selectedBatchId === "all") return;
    if (pausedStageFileIds.length === 0) return;
    setBulkAction("run-batch");
    try {
      // “继续当前批次”只恢复暂停在当前阶段的文件，避免误触已完成或未到本阶段的文件。
      const result = await retryFilesBulk({
        file_ids: pausedStageFileIds,
        retry_from: meta.retryFrom,
        target_step: meta.targetStep,
      });
      summarizeBulk(result, `当前批次已继续${meta.label}`);
      await refresh();
    } catch (err) {
      toast.error(getApiErrorMessage(err, `启动当前批次${meta.label}失败`));
    } finally {
      setBulkAction(null);
    }
  }, [meta.label, meta.retryFrom, meta.targetStep, pausedStageFileIds, refresh, selectedBatchId, summarizeBulk]);

  const pauseBulkForSelected = useCallback(async () => {
    if (selectedPausableIds.length === 0) return;
    setBulkAction("pause-selected");
    try {
      // 暂停保留已完成产物，后端会撤销运行中的 Celery task 并把文件标记为可继续。
      const result = await pauseFilesBulk({ file_ids: selectedPausableIds });
      summarizeBulk(result, "已暂停选中文件");
      await refresh();
    } catch (err) {
      toast.error(getApiErrorMessage(err, "批量暂停失败"));
    } finally {
      setBulkAction(null);
    }
  }, [refresh, selectedPausableIds, summarizeBulk]);

  const cancelBulkForSelected = useCallback(async () => {
    if (selectedVisibleIds.length === 0) return;
    if (!window.confirm(`确定取消选中的 ${selectedVisibleIds.length} 个导入任务吗？`)) return;
    setBulkAction("cancel-selected");
    try {
      const result = await cancelFilesBulk({ file_ids: selectedVisibleIds });
      summarizeBulk(result, "已取消选中文件");
      setSelectedIds(new Set());
      await refresh();
    } catch (err) {
      toast.error(getApiErrorMessage(err, "批量取消失败"));
    } finally {
      setBulkAction(null);
    }
  }, [refresh, selectedVisibleIds, summarizeBulk]);

  const handleRun = useCallback(
    async (file: FileInfo) => {
      setBusyRunIds((prev) => new Set(prev).add(file.file_id));
      try {
        await retryFile(file.file_id, {
          retry_from: meta.retryFrom,
          target_step: meta.targetStep,
        });
        toast.success(`已启动${meta.label}`);
        await refresh();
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
    [meta.label, meta.retryFrom, meta.targetStep, refresh],
  );

  const handlePause = useCallback(
    async (file: FileInfo) => {
      setBusyPauseIds((prev) => new Set(prev).add(file.file_id));
      try {
        await pauseFileStage(file.file_id);
        toast.success("阶段已暂停");
        await refresh();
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
    [refresh],
  );

  const handleCancelImport = useCallback(
    async (file: FileInfo) => {
      if (!window.confirm(`确定取消导入 ${file.filename} 吗？`)) return;
      setBusyCancelIds((prev) => new Set(prev).add(file.file_id));
      try {
        await cancelFile(file.file_id);
        toast.success("导入已取消");
        await refresh();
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
    [refresh],
  );

  return (
    <main className="min-h-screen bg-slate-50 p-6">
      <div className="mx-auto max-w-7xl space-y-5">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-3xl font-bold text-slate-900">导入中心</h1>
            <p className="mt-2 text-sm text-slate-500">{meta.description}</p>
          </div>
          <nav className="flex flex-wrap gap-3 text-sm">
            <Link href="/review" className="rounded-md border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">
              审核区
            </Link>
            <Link href="/files" className="rounded-md border bg-white px-4 py-2 text-slate-700 hover:bg-slate-50">
              文件库
            </Link>
          </nav>
        </header>

        <section className="grid gap-3 md:grid-cols-3">
          {nav.map((item) => (
            <Link
              key={item.route}
              href={item.route}
              className={`rounded-md border px-4 py-4 ${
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

        <section className="rounded-md border bg-white p-4 shadow-sm">
          <div className="grid gap-4 lg:grid-cols-[minmax(260px,360px)_1fr]">
            <div className="space-y-3">
              <label className="block text-sm font-medium text-slate-700" htmlFor="import-batch-select">
                导入批次
              </label>
              <select
                id="import-batch-select"
                value={selectedBatchId}
                onChange={handleBatchChange}
                className="w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-800"
              >
                <option value="all">全部批次</option>
                {batches.map((batch) => (
                  <option key={batch.batch_id} value={batch.batch_id}>
                    {batch.name}（{batch.total_count}）
                  </option>
                ))}
              </select>
              {step === "mineru" && (
                <input
                  ref={batchNameInputRef}
                  type="text"
                  defaultValue={batchName}
                  onChange={(event) => setBatchName(event.currentTarget.value)}
                  className="w-full rounded-md border border-slate-300 px-3 py-2 text-sm text-slate-800"
                  placeholder="新批次名称"
                />
              )}
            </div>
            <div className="grid gap-3 sm:grid-cols-4">
              <div className="rounded-md border border-slate-200 p-3">
                <p className="text-xs text-slate-500">总文件</p>
                <p className="mt-1 text-2xl font-semibold text-slate-900">{totals.total_count}</p>
              </div>
              <div className="rounded-md border border-slate-200 p-3">
                <p className="text-xs text-slate-500">运行中</p>
                <p className="mt-1 text-2xl font-semibold text-blue-700">{totals.running_count}</p>
              </div>
              <div className="rounded-md border border-slate-200 p-3">
                <p className="text-xs text-slate-500">失败/暂停</p>
                <p className="mt-1 text-2xl font-semibold text-amber-700">
                  {totals.failed_count + totals.paused_count}
                </p>
              </div>
              <div className="rounded-md border border-slate-200 p-3">
                <p className="text-xs text-slate-500">待审核</p>
                <p className="mt-1 text-2xl font-semibold text-emerald-700">
                  {totals.review_pending_count}
                </p>
              </div>
            </div>
          </div>
        </section>

        {step === "mineru" && (
          <section className="rounded-md border bg-white p-5 shadow-sm">
            <div
              {...getRootProps()}
              data-testid="import-dropzone"
              onClick={() => fileInputRef.current?.click()}
              className={`rounded-md border-2 border-dashed p-6 text-center transition ${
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
                className="relative inline-flex cursor-pointer items-center gap-2 overflow-hidden rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 aria-disabled:pointer-events-none aria-disabled:opacity-40"
              >
                <Upload className="h-4 w-4" aria-hidden="true" />
                {uploading ? "上传中" : "选择文件"}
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
                  onChange={handleFileSelection}
                />
              </span>
              <span
                role="button"
                aria-label="选择文件夹"
                tabIndex={uploading ? -1 : 0}
                aria-disabled={uploading}
                className="relative inline-flex cursor-pointer items-center gap-2 overflow-hidden rounded-md border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-100 aria-disabled:pointer-events-none aria-disabled:opacity-40"
              >
                <FolderOpen className="h-4 w-4" aria-hidden="true" />
                {uploading ? "上传中" : "选择文件夹"}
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
                  onChange={handleFolderSelection}
                />
              </span>
              <button
                type="button"
                onClick={() => void uploadPendingFiles()}
                disabled={uploading || pendingFiles.length === 0 || batchName.trim() === ""}
                className="inline-flex items-center gap-2 rounded-md bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                <RefreshCw className="h-4 w-4" aria-hidden="true" />
                {uploading ? "上传中" : "上传待处理"}
              </button>
              <button
                type="button"
                onClick={clearPendingFiles}
                disabled={uploading || pendingFiles.length === 0}
                data-testid="clear-pending-files"
                className="rounded-md border border-red-200 bg-white px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50 disabled:opacity-40"
              >
                清空
              </button>
            </div>
            <div className="mt-4 rounded-md border border-slate-200 bg-slate-50 p-4">
              <div className="flex items-center justify-between gap-3">
                <p className="text-sm font-medium text-slate-700">
                  待上传队列 {pendingFiles.length} 个文件
                </p>
                <p className="text-xs text-slate-500">上传时会归入当前批次或上方新批次名称。</p>
              </div>
              {pendingFiles.length === 0 ? (
                <p className="mt-3 text-sm text-slate-500">当前还没有待上传文件。</p>
              ) : (
                <div className="mt-3 max-h-56 overflow-y-auto">
                  <table className="w-full table-fixed text-left text-sm">
                    <tbody className="divide-y divide-slate-200">
                      {pendingFiles.map((item) => (
                        <tr key={item.id} className="bg-white">
                          <td className="truncate px-3 py-2 font-medium text-slate-800">{item.path}</td>
                          <td className="w-28 px-3 py-2 text-xs text-slate-500">
                            {formatFileSize(item.size)}
                          </td>
                          <td className="w-20 px-3 py-2 text-right">
                            <button
                              type="button"
                              onClick={() =>
                                setPendingFiles((prev) =>
                                  prev.filter((pending) => pending.id !== item.id),
                                )
                              }
                              disabled={uploading}
                              className="rounded-md border border-slate-200 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                            >
                              移除
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </section>
        )}

        <section className="rounded-md border bg-white shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 p-4">
            <div>
              <p className="text-sm font-semibold text-slate-900">{meta.label}任务</p>
              <p className="mt-1 text-xs text-slate-500">
                当前列表 {files.length} 个，已选 {selectedVisibleIds.length} 个
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => void runBulkForSelected()}
                disabled={selectedRunnableIds.length === 0 || bulkAction !== null}
                className="inline-flex items-center gap-2 rounded-md bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40"
              >
                <Play className="h-4 w-4" aria-hidden="true" />
                运行选中
              </button>
              <button
                type="button"
                onClick={() => void runCurrentBatch()}
                disabled={selectedBatchId === "all" || pausedStageFileIds.length === 0 || bulkAction !== null}
                className="inline-flex items-center gap-2 rounded-md border border-blue-200 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-40"
              >
                <RefreshCw className="h-4 w-4" aria-hidden="true" />
                继续当前批次
              </button>
              <button
                type="button"
                onClick={() => void pauseBulkForSelected()}
                disabled={selectedPausableIds.length === 0 || bulkAction !== null}
                className="inline-flex items-center gap-2 rounded-md border px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                <Pause className="h-4 w-4" aria-hidden="true" />
                暂停选中
              </button>
              <button
                type="button"
                onClick={() => void cancelBulkForSelected()}
                disabled={selectedVisibleIds.length === 0 || bulkAction !== null}
                className="inline-flex items-center gap-2 rounded-md border border-red-200 px-3 py-2 text-sm font-medium text-red-600 hover:bg-red-50 disabled:opacity-40"
              >
                <XCircle className="h-4 w-4" aria-hidden="true" />
                取消选中
              </button>
            </div>
          </div>

          {loading ? (
            <div className="p-8 text-sm text-slate-500">正在加载阶段文件...</div>
          ) : files.length === 0 ? (
            <div className="p-8 text-sm text-slate-500">当前阶段没有可处理文件。</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full table-fixed text-left text-sm">
                <thead className="border-b border-slate-200 bg-slate-50 text-xs uppercase text-slate-500">
                  <tr>
                    <th className="w-12 px-4 py-3">
                      <input
                        type="checkbox"
                        aria-label="选择当前页全部文件"
                        checked={allVisibleSelected}
                        onChange={toggleAllVisible}
                        className="h-4 w-4 rounded border-slate-300"
                      />
                    </th>
                    <th className="w-[34%] px-4 py-3">文件</th>
                    <th className="w-28 px-4 py-3">状态</th>
                    <th className="w-36 px-4 py-3">本阶段</th>
                    <th className="w-28 px-4 py-3">草稿</th>
                    <th className="w-52 px-4 py-3">错误</th>
                    <th className="w-64 px-4 py-3 text-right">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200">
                  {files.map((file) => {
                    const displayStepStatus = getDisplayStepStatus(file, step);
                    const progress = getStepProgress(file, step);
                    const canPause = canPauseCurrentStep(file, step);
                    const canRun = canRunCurrentStep(file, step);
                    return (
                      <tr key={file.file_id} className="bg-white hover:bg-slate-50">
                        <td className="px-4 py-3">
                          <input
                            type="checkbox"
                            aria-label={`选择 ${file.filename}`}
                            checked={selectedIds.has(file.file_id)}
                            onChange={() => toggleSelected(file.file_id)}
                            className="h-4 w-4 rounded border-slate-300"
                          />
                        </td>
                        <td className="px-4 py-3">
                          <p className="truncate font-medium text-slate-900">{file.filename}</p>
                          <p className="mt-1 truncate text-xs text-slate-500">
                            {file.batch_name || "未归入批次"} · {file.file_id}
                          </p>
                        </td>
                        <td className="px-4 py-3 text-slate-700">
                          {parseStatusLabel(file.parse_status)}
                        </td>
                        <td className="px-4 py-3">
                          <div className="h-2 overflow-hidden rounded-full bg-slate-100">
                            <div
                              role="progressbar"
                              aria-label={`${meta.label}进度 ${progress}%`}
                              aria-valuemin={0}
                              aria-valuemax={100}
                              aria-valuenow={progress}
                              className="h-full rounded-full bg-blue-600"
                              style={{ width: `${progress}%` }}
                            />
                          </div>
                          <p className="mt-1 text-xs text-slate-500">
                            {statusLabel(displayStepStatus)} · {progress}%
                          </p>
                        </td>
                        <td className="px-4 py-3 text-slate-700">
                          {file.draft_count} 题
                          {file.low_confidence_count > 0 && (
                            <span className="ml-1 text-amber-700">
                              / {file.low_confidence_count} 低置信
                            </span>
                          )}
                        </td>
                        <td className="truncate px-4 py-3 text-red-600">
                          {file.error?.message || "-"}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="flex justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => void handleRun(file)}
                              disabled={!canRun || busyRunIds.has(file.file_id)}
                              className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-40"
                            >
                              {busyRunIds.has(file.file_id) ? "启动中" : "运行"}
                            </button>
                            <button
                              type="button"
                              onClick={() => void handlePause(file)}
                              disabled={!canPause || busyPauseIds.has(file.file_id)}
                              className="rounded-md border px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                            >
                              {busyPauseIds.has(file.file_id) ? "暂停中" : "暂停"}
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleCancelImport(file)}
                              disabled={busyCancelIds.has(file.file_id)}
                              className="rounded-md border border-red-200 px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50 disabled:opacity-40"
                            >
                              {busyCancelIds.has(file.file_id) ? "取消中" : "取消"}
                            </button>
                            {file.parse_status === "review_pending" && (
                              <Link
                                href={`/review?file_id=${file.file_id}`}
                                className="rounded-md border px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50"
                              >
                                审核
                              </Link>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </main>
  );
}
