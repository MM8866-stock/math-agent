type StatusKind =
  | "classification"
  | "content"
  | "metadata"
  | "quality"
  | "review"
  | "questionType";

const STATUS_LABELS: Record<StatusKind, Record<string, string>> = {
  // 后端状态值保持英文稳定，前端在这里集中翻译成审核人员能理解的中文标签。
  classification: {
    pending: "待分类",
    suggested: "系统建议",
    confirmed: "已确认",
    skipped: "已跳过",
    failed: "分类失败",
  },
  content: {
    pending: "待判定",
    ready: "可入库",
    needs_review: "需修题",
    published: "已发布",
    rejected: "已拒绝",
  },
  metadata: {
    pending: "待处理",
    suggested: "系统建议",
    confirmed: "已确认",
    skipped: "已跳过",
    failed: "分类失败",
  },
  quality: {
    draft: "草稿",
    published: "已发布",
    deleted: "已删除",
  },
  review: {
    pending: "待审核",
    needs_review: "需复核",
    approved: "已通过",
    rejected: "已拒绝",
    merged: "已合并",
    split: "已拆分",
    published: "已发布",
  },
  questionType: {
    choice: "选择题",
    fill_blank: "填空题",
    subjective: "解答题",
    proof: "证明题",
  },
};

export function getStatusLabel(kind: StatusKind, status?: string | null) {
  if (!status) return "待处理";
  return STATUS_LABELS[kind][status] || status;
}

export function getMetadataStatusTone(status?: string | null) {
  // 元数据状态的颜色提示审核风险：确认用绿色，建议/失败用更醒目的提示色。
  if (status === "confirmed") return "bg-emerald-100 text-emerald-700";
  if (status === "suggested") return "bg-amber-100 text-amber-800";
  if (status === "failed") return "bg-red-100 text-red-700";
  if (status === "skipped") return "bg-slate-100 text-slate-600";
  return "bg-slate-100 text-slate-600";
}

export function getContentStatusTone(status?: string | null) {
  // 内容状态直接影响能否发布，颜色用于在审核页和题库页快速识别风险。
  if (status === "published") return "bg-emerald-100 text-emerald-700";
  if (status === "ready") return "bg-blue-100 text-blue-700";
  if (status === "needs_review") return "bg-amber-100 text-amber-800";
  if (status === "rejected") return "bg-red-100 text-red-700";
  return "bg-slate-100 text-slate-600";
}

export function getQualityStatusTone(status?: string | null) {
  if (status === "published") return "bg-emerald-100 text-emerald-700";
  if (status === "deleted") return "bg-red-100 text-red-700";
  return "bg-slate-100 text-slate-600";
}

export function formatPublishWarning(warning: string) {
  // 后端发布警告是机器可比对的短码，前端负责转换成可操作的中文建议。
  if (warning === "content_status=needs_review") {
    return "内容仍标记为需修题，建议回到审核页确认题干、答案和解析。";
  }
  if (warning.startsWith("metadata_status=")) {
    const status = warning.split("=", 2)[1];
    return `元数据仍为${getStatusLabel("metadata", status)}，建议确认知识点和难度后再用于正式题库。`;
  }
  if (warning === "difficulty_score is null") {
    return "缺少难度分，题库筛选和组卷时可能无法按难度精确命中。";
  }
  if (warning.startsWith("classification_error:")) {
    return `元数据分类曾失败：${warning.replace("classification_error:", "").trim()}`;
  }
  if (warning === "published in quick mode") {
    return "本题通过快速发布入库，已跳过部分严格校验。";
  }
  return warning;
}
