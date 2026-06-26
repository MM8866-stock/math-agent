import type { AxiosError } from "axios";

import type { FileInfo, ImportBatchSummary } from "@/lib/api";
import type { ImportStep } from "@/lib/import-stages";
import { isSupportedImportFile } from "@/lib/import-workspace";

type ApiErrorResponse = { error?: { message?: string } };

export type PendingImportFile = {
  id: string;
  file: File;
  path: string;
  size: number;
};

export type BatchChoice = "all" | string;
export type RefreshOptions = { silent?: boolean };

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
export function getApiErrorMessage(err: unknown, fallback: string) {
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
export function getStepStatus(file: FileInfo, step: ImportStep) {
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
export function getStepProgress(file: FileInfo, step: ImportStep) {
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
export function statusLabel(value?: string | null) {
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
export function parseStatusLabel(value: string) {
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
export function isImportComplete(file: FileInfo) {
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
export function hasMineruArtifacts(file: FileInfo) {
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
export function hasSplitArtifacts(file: FileInfo) {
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
export function stepFromParseStatus(value: string): ImportStep | null {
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
export function isStageActive(file: FileInfo, step: ImportStep) {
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
export function isPausedAtCurrentStep(file: FileInfo, step: ImportStep) {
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
export function canRunCurrentStep(file: FileInfo, step: ImportStep) {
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
export function canPauseCurrentStep(file: FileInfo, step: ImportStep) {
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
export function getDisplayStepStatus(file: FileInfo, step: ImportStep) {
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
export function shouldShowInMineruStage(file: FileInfo) {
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
export function shouldShowInSplitStage(file: FileInfo) {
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
export function shouldShowInClassifyStage(file: FileInfo) {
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
export function filesFromInput(input: HTMLInputElement) {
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
export function batchTotals(batch: ImportBatchSummary | null, batches: ImportBatchSummary[]) {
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

