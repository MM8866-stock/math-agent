"use client";

import Link from "next/link";
import { type FileInfo } from "@/lib/api";
import { type ImportStep } from "@/lib/import-stages";

/**
 * 读取文件在指定阶段的进度百分比。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * 0 到 100 的整数进度。
 */
function progressForStep(file: FileInfo, step: ImportStep) {
  // 后端返回三阶段 steps；当前阶段卡片只读取自己的进度。
  const entry = file.latest_task?.steps?.find((item) => item.step === step);
  return Math.round((entry?.progress ?? 0) * 100);
}

/**
 * 读取文件在指定阶段的状态。
 *
 * 参数:
 * file: 文件信息。
 * step: 导入阶段。
 *
 * 返回:
 * 阶段状态；缺失时返回 queued。
 */
function statusForStep(file: FileInfo, step: ImportStep) {
  // 没有该阶段记录时默认 queued，表示此阶段尚未运行或等待上游完成。
  return file.latest_task?.steps?.find((item) => item.step === step)?.status ?? "queued";
}

/**
 * 把阶段状态转换为中文标签。
 *
 * 参数:
 * value: 阶段状态值。
 *
 * 返回:
 * 卡片展示用状态文本。
 */
function statusLabel(value: string) {
  if (value === "running") return "进行中";
  if (value === "succeeded") return "已完成";
  if (value === "failed") return "失败";
  if (value === "canceled") return "已暂停";
  return "待处理";
}

/**
 * 根据阶段状态生成主操作按钮文案。
 *
 * 参数:
 * status: 阶段状态值。
 *
 * 返回:
 * 运行、重试或重新运行文案。
 */
function actionLabel(status: string) {
  // 同一个按钮按阶段状态表达“首次运行/重试/重新运行”，减少导入页操作分叉。
  if (status === "failed" || status === "canceled") return "重试本阶段";
  if (status === "succeeded") return "重新运行本阶段";
  return "运行本阶段";
}

/**
 * 渲染导入阶段中的单个文件卡片。
 *
 * 参数:
 * file: 文件信息。
 * step: 当前导入阶段。
 * onRun: 运行或重试当前阶段的回调。
 * onPause: 暂停当前阶段的回调。
 * onCancelImport: 取消导入的回调。
 * running: 是否正在触发运行。
 * pausing: 是否正在触发暂停。
 * canceling: 是否正在触发取消。
 *
 * 返回:
 * 展示文件状态、阶段进度和操作按钮的卡片。
 */
export function StageFileCard({
  file,
  step,
  onRun,
  onPause,
  onCancelImport,
  running,
  pausing,
  canceling,
}: {
  file: FileInfo;
  step: ImportStep;
  onRun: (file: FileInfo) => void;
  onPause: (file: FileInfo) => void;
  onCancelImport: (file: FileInfo) => void;
  running?: boolean;
  pausing?: boolean;
  canceling?: boolean;
}) {
  const progress = progressForStep(file, step);
  const status = statusForStep(file, step);
  const taskStatus = file.latest_task?.status;
  // 只有当前阶段真实 running 时才允许暂停；成功/失败/待处理阶段只能运行或重试。
  const canPause = taskStatus === "running" && status === "running";
  const canRun = status !== "running";

  return (
    <article className="rounded-2xl border bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h3 className="truncate text-lg font-semibold text-slate-900">
            {file.filename}
          </h3>
          <p className="mt-1 text-sm text-slate-500">
            {file.file_id} · 草稿 {file.draft_count} 题 · 低置信 {file.low_confidence_count} 题
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-600">
            {statusLabel(status)}
          </span>
          <button
            type="button"
            onClick={() => onRun(file)}
            disabled={!canRun || running}
            className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-40"
          >
            {running ? "启动中" : actionLabel(status)}
          </button>
          <button
            type="button"
            onClick={() => onPause(file)}
            disabled={!canPause || pausing}
            className="rounded-lg border px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
          >
            {pausing ? "暂停中" : "暂停"}
          </button>
          <button
            type="button"
            onClick={() => onCancelImport(file)}
            disabled={canceling}
            className="rounded-lg border border-red-200 px-4 py-2 text-sm font-medium text-red-600 hover:bg-red-50 disabled:opacity-40"
          >
            {canceling ? "取消中" : "取消导入"}
          </button>
          {file.parse_status === "review_pending" && (
            <Link
              href={`/review?file_id=${file.file_id}`}
              className="rounded-lg border px-4 py-2 text-sm font-medium text-emerald-700 hover:bg-emerald-50"
            >
              进入审核
            </Link>
          )}
        </div>
      </div>
      <div className="mt-4">
        <div className="h-2 overflow-hidden rounded-full bg-slate-100">
          <div
            className="h-full rounded-full bg-blue-600 transition-all"
            style={{ width: `${progress}%` }}
          />
        </div>
        <div className="mt-2 flex items-center justify-between text-sm text-slate-500">
          <span>本阶段进度 {progress}%</span>
          <span>{statusLabel(status)}</span>
        </div>
        {file.error?.message && (
          <p className="mt-2 text-sm text-red-600">{file.error.message}</p>
        )}
      </div>
    </article>
  );
}
