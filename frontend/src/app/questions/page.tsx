"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import { Skeleton } from "@/components/Skeleton";
import LatexRenderer from "@/components/LatexRenderer";
import {
  searchQuestions,
  getQuestionDetail,
  listTopics,
  type QuestionDetail,
  type QuestionSummary,
  type TopicItem,
} from "@/lib/api";
import {
  getContentStatusTone,
  getMetadataStatusTone,
  getQualityStatusTone,
  getStatusLabel,
} from "@/lib/status-labels";

type ViewMode = "cards" | "table";

type SearchFormState = {
  query: string;
  subject: string;
  questionType: string;
  hasAnswer: string;
  stage: string;
  grade: string;
  sourceYear: string;
  sourceRegion: string;
  licenseType: string;
  topicId: string;
  difficulty: string;
  contentStatus: string;
  metadataStatus: string;
  sortMode: string;
  pageSize: number;
};

const EMPTY_SEARCH_FORM: SearchFormState = {
  // 重置搜索时回到“浏览全库”的业务视角，页大小默认放大便于人工扫题。
  query: "",
  subject: "",
  questionType: "",
  hasAnswer: "",
  stage: "",
  grade: "",
  sourceYear: "",
  sourceRegion: "",
  licenseType: "",
  topicId: "",
  difficulty: "",
  contentStatus: "",
  metadataStatus: "",
  sortMode: "newest",
  pageSize: 100,
};

const TYPE_LABEL: Record<string, string> = {
  choice: "选择题",
  fill_blank: "填空题",
  subjective: "解答题",
  proof: "证明题",
};

const SUBJECT_LABEL: Record<string, string> = {
  math: "数学",
  physics: "物理",
  chemistry: "化学",
};

const DIFFICULTY_EVIDENCE_LABEL: Record<string, string> = {
  step_depth: "步骤层级",
  method_entry: "方法入口",
  exam_position: "考查位置",
  case_parameter: "分类与参数",
  knowledge_span: "知识跨度",
  calculation_load: "计算量",
  condition_transform: "条件转化",
  representation_integration: "表征整合",
};

/**
 * 获取学科中文标签。
 *
 * 参数:
 * subject: 后端学科标识。
 *
 * 返回:
 * 中文学科名；未知值返回原值。
 */
function getSubjectLabel(subject?: string | null) {
  if (!subject) return "-";
  return SUBJECT_LABEL[subject] || subject;
}

/**
 * 生成答案预览文本。
 *
 * 参数:
 * answer: 正式题答案文本。
 *
 * 返回:
 * 最多 80 字的答案摘要；无答案时返回缺答案。
 */
function getAnswerPreview(answer?: string | null) {
  if (!answer) return "缺答案";
  return answer.length > 80 ? `${answer.slice(0, 80)}...` : answer;
}

/**
 * 生成题目知识点和难度摘要。
 *
 * 参数:
 * item: 包含知识点、难度标签和难度分的题目摘要。
 *
 * 返回:
 * 主知识点、难度标签和难度分拼接文本。
 */
function getTopicText(item: Pick<QuestionSummary, "knowledge_points" | "difficulty_label" | "difficulty_score">) {
  // 卡片上优先展示主知识点、难度标签和难度分，帮助快速判断题目定位。
  const topic = item.knowledge_points?.[0]?.name || "未分类";
  const difficulty = item.difficulty_label || "未定难度";
  const score = item.difficulty_score != null ? ` · ${item.difficulty_score}分` : "";
  return `${topic} · ${difficulty}${score}`;
}

/**
 * 生成元数据状态说明。
 *
 * 参数:
 * status: 元数据状态值。
 *
 * 返回:
 * 告知题库使用风险的中文提示。
 */
function getMetadataHint(status?: string | null) {
  // 元数据提示告诉用户这道题能否稳定用于筛选、组卷和质量审计。
  if (status === "confirmed") return "知识点和难度已人工确认。";
  if (status === "suggested") return "当前是系统建议，建议在审核页确认后再用于组卷。";
  if (status === "failed") return "自动分类失败，需要人工补充知识点和难度。";
  if (status === "skipped") return "本题已跳过元数据确认，筛选和组卷命中可能不稳定。";
  return "尚未完成知识点和难度处理。";
}

/**
 * 生成内容状态说明。
 *
 * 参数:
 * status: 内容状态值。
 *
 * 返回:
 * 面向题库使用风险的中文提示。
 */
function getContentHint(status?: string | null) {
  // 内容状态提示面向题库使用风险，而不是重复展示后端状态值。
  if (status === "published") return "题目已经发布到正式题库。";
  if (status === "ready") return "内容已标记为可入库。";
  if (status === "needs_review") return "题干、答案或解析仍建议复核。";
  if (status === "rejected") return "内容已拒绝入库。";
  return "内容状态尚未判定。";
}

/**
 * 从难度元数据中提取可展示证据。
 *
 * 参数:
 * meta: 正式题难度元数据。
 *
 * 返回:
 * 非空维度证据键值列表。
 */
function getDifficultyEvidence(meta?: Record<string, unknown> | null) {
  // 难度评分 evidence 是结构化 JSON，页面只展示非空维度，避免噪声占屏。
  const evidence = meta?.evidence;
  if (!evidence || typeof evidence !== "object" || Array.isArray(evidence)) {
    return [];
  }

  return Object.entries(evidence as Record<string, unknown>)
    .map(([key, value]) => [key, String(value || "").trim()] as const)
    .filter(([, value]) => value.length > 0);
}

/**
 * 获取难度证据维度中文标签。
 *
 * 参数:
 * key: 难度维度 key。
 *
 * 返回:
 * 中文维度名；未知维度返回原 key。
 */
function getDifficultyEvidenceLabel(key: string) {
  return DIFFICULTY_EVIDENCE_LABEL[key] || key;
}

/**
 * 格式化题目来源页码。
 *
 * 参数:
 * pages: 题目来源页数组。
 *
 * 返回:
 * 页码列表文本；没有来源时返回占位符。
 */
function formatSourcePages(pages?: Array<Record<string, unknown>> | null) {
  if (!pages || pages.length === 0) return "-";

  return pages
    .map((page) => {
      const pageNo = page.page_no;
      return typeof pageNo === "number" ? `第 ${pageNo} 页` : null;
    })
    .filter(Boolean)
    .join("、") || `${pages.length} 处来源`;
}

/**
 * 渲染带关键词高亮的题干文本。
 *
 * 参数:
 * text: 原始题干文本。
 * keyword: 搜索关键词。
 * fileId: 题目来源文件编号，用于渲染 MinerU 图片。
 *
 * 返回:
 * 保留公式结构并高亮普通文本命中的 React 节点。
 */
function renderHighlightedText(
  text: string,
  keyword: string,
  fileId?: string | null,
): React.ReactNode {
  // 关键词高亮只处理普通文本片段，公式交给 LatexRenderer，避免破坏 $...$ 结构。
  const trimmedKeyword = keyword.trim();
  if (!trimmedKeyword) return <LatexRenderer text={text} fileId={fileId ?? undefined} />;

  const parts: React.ReactNode[] = [];
  const latexPattern = /\$\$[\s\S]*?\$\$|\$[^$\n]+?\$/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = latexPattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(
        renderHighlightedPlainText(
          text.slice(lastIndex, match.index),
          trimmedKeyword,
          `text-${lastIndex}`,
        ),
      );
    }
    parts.push(
      <LatexRenderer key={`latex-${match.index}`} text={match[0]} fileId={fileId ?? undefined} />,
    );
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    parts.push(
      renderHighlightedPlainText(
        text.slice(lastIndex),
        trimmedKeyword,
        `text-${lastIndex}`,
      ),
    );
  }

  return parts.length > 0 ? parts : <LatexRenderer text={text} fileId={fileId ?? undefined} />;
}

/**
 * 高亮普通文本中的搜索关键词。
 *
 * 参数:
 * text: 不包含公式的普通文本片段。
 * trimmedKeyword: 已去首尾空白的关键词。
 * keyPrefix: React key 前缀。
 *
 * 返回:
 * 普通文本和 mark 节点数组。
 */
function renderHighlightedPlainText(
  text: string,
  trimmedKeyword: string,
  keyPrefix: string,
) {
  // 用户输入先转义再生成正则，防止特殊字符把搜索词当成正则语法。
  const escapedKeyword = trimmedKeyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const keywordPattern = new RegExp(`(${escapedKeyword})`, "gi");
  const parts = text.split(keywordPattern);

  return parts.map((part, index) => {
    if (part.toLocaleLowerCase() !== trimmedKeyword.toLocaleLowerCase()) {
      return <React.Fragment key={`${keyPrefix}-${index}`}>{part}</React.Fragment>;
    }

    return (
      <mark key={`${keyPrefix}-${index}`} className="rounded bg-yellow-200 px-1">
        {part}
      </mark>
    );
  });
}

/**
 * 渲染题目详情中的字段块。
 *
 * 参数:
 * label: 字段标题。
 * children: 字段内容。
 *
 * 返回:
 * 带标题和内容的详情块。
 */
function FieldBlock({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-2xl border bg-white p-4">
      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-400">
        {label}
      </p>
      <div className="text-sm text-slate-800">{children}</div>
    </div>
  );
}

/**
 * 渲染正式题库搜索和详情页面。
 *
 * 返回:
 * 题库筛选表单、卡片/表格列表、详情展开和难度证据展示。
 */
export default function QuestionsPage() {
  const [query, setQuery] = useState("");
  const [subject, setSubject] = useState("");
  const [questionType, setQuestionType] = useState("");
  const [hasAnswer, setHasAnswer] = useState("");
  const [stage, setStage] = useState("");
  const [grade, setGrade] = useState("");
  const [sourceYear, setSourceYear] = useState("");
  const [sourceRegion, setSourceRegion] = useState("");
  const [licenseType, setLicenseType] = useState("");
  const [topicId, setTopicId] = useState("");
  const [difficulty, setDifficulty] = useState("");
  const [contentStatus, setContentStatus] = useState("");
  const [metadataStatus, setMetadataStatus] = useState("");
  const [sortMode, setSortMode] = useState("newest");
  const [topics, setTopics] = useState<TopicItem[]>([]);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(100);
  const [total, setTotal] = useState(0);
  const [results, setResults] = useState<QuestionSummary[]>([]);
  const [details, setDetails] = useState<Record<string, QuestionDetail>>({});
  const [detailErrors, setDetailErrors] = useState<Record<string, string>>({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [viewMode, setViewMode] = useState<ViewMode>("cards");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const didInitialSearch = useRef(false);
  // details 的同步镜像用于详情缓存判断；详情按选择/展开懒加载，避免每次搜索都请求全量详情。
  const detailsRef = useRef<Record<string, QuestionDetail>>({});
  const inflightDetails = useRef<Set<string>>(new Set());
  const searchForm = useMemo<SearchFormState>(
    () => ({
      query,
      subject,
      questionType,
      hasAnswer,
      stage,
      grade,
      sourceYear,
      sourceRegion,
      licenseType,
      topicId,
      difficulty,
      contentStatus,
      metadataStatus,
      sortMode,
      pageSize,
    }),
    [
      contentStatus,
      difficulty,
      grade,
      hasAnswer,
      licenseType,
      metadataStatus,
      pageSize,
      query,
      questionType,
      sortMode,
      sourceRegion,
      sourceYear,
      stage,
      subject,
      topicId,
    ],
  );

  const ensureDetail = useCallback(async (id: string | null) => {
    // 同一道题详情只允许一个在途请求，防止快速点击/展开造成重复加载。
    if (!id || detailsRef.current[id] || inflightDetails.current.has(id)) return;
    inflightDetails.current.add(id);
    try {
      const detail = await getQuestionDetail(id);
      detailsRef.current = { ...detailsRef.current, [id]: detail };
      setDetails(detailsRef.current);
      setDetailErrors((prev) => {
        if (!prev[id]) return prev;
        const next = { ...prev };
        delete next[id];
        return next;
      });
    } catch (err) {
      console.error("Failed to load question detail:", err);
      setDetailErrors((prev) => ({
        ...prev,
        [id]: err instanceof Error ? err.message : "详情加载失败，请稍后重试",
      }));
    } finally {
      inflightDetails.current.delete(id);
    }
  }, []);

  const doSearch = useCallback(
    async (nextPage = page, overrides: Partial<SearchFormState> = {}) => {
      // 组合筛选统一从 searchForm 派生，快捷按钮可通过 overrides 临时覆盖某些条件。
      const form: SearchFormState = { ...searchForm, ...overrides };

      setLoading(true);
      try {
        setError("");
        const res = await searchQuestions({
          q: form.query,
          subject: form.subject,
          stage: form.stage,
          grade: form.grade,
          question_type: form.questionType,
          has_answer:
            form.hasAnswer === "" ? undefined : form.hasAnswer === "true",
          source_year: form.sourceYear ? Number(form.sourceYear) : undefined,
          source_region: form.sourceRegion,
          license_type: form.licenseType,
          topic_id: form.topicId,
          difficulty: form.difficulty ? Number(form.difficulty) : undefined,
          content_status: form.contentStatus,
          metadata_status: form.metadataStatus,
          sort: form.sortMode,
          page: nextPage,
          page_size: form.pageSize,
        });
        const sortedItems = res.items;
        setResults(sortedItems);
        setTotal(res.total);
        setPage(res.page);
        // 新一轮搜索会替换结果集，旧详情缓存和展开状态必须清空，避免展示错题详情。
        detailsRef.current = {};
        inflightDetails.current.clear();
        setDetails({});
        setExpanded(new Set());
        setSelectedId(sortedItems[0]?.question_id ?? null);
        setDetailErrors({});
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "题库查询失败，请稍后重试",
        );
      } finally {
        setLoading(false);
      }
    },
    [page, searchForm],
  );

  useEffect(() => {
    // 题库筛选默认加载数学知识点；其他学科扩展后可按 subject 参数复用接口。
    void listTopics("math")
      .then((res) => setTopics(res.chapters.flatMap((chapter) => chapter.topics)))
      .catch((err) => console.error("Failed to load topics:", err));
  }, []);

  useEffect(() => {
    // React 严格模式下 effect 可能重复执行，用 ref 保证首次浏览只触发一次全库搜索。
    if (didInitialSearch.current) return;
    didInitialSearch.current = true;
    const timer = window.setTimeout(() => {
      void doSearch(1);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [doSearch]); // initial full database browse

  useEffect(() => {
    // 右侧详情面板随选中题目懒加载，列表卡片仍保持轻量 summary。
    void ensureDetail(selectedId);
  }, [selectedId, ensureDetail]);

  const selected = selectedId ? details[selectedId] : null;
  const facets = useMemo(() => {
    // facets 只统计当前页结果，作为人工扫题时的快速概览，不代表全库分布。
    const byType = new Map<string, number>();
    const bySubject = new Map<string, number>();
    results.forEach((item) => {
      byType.set(item.question_type, (byType.get(item.question_type) || 0) + 1);
      bySubject.set(item.subject, (bySubject.get(item.subject) || 0) + 1);
    });
    return {
      byType,
      bySubject,
      withAnswer: results.filter((item) => Boolean(item.answer_text)).length,
    };
  }, [results]);

  const resetSearch = () => {
    // 重置不仅清空控件，还立即用默认表单重新查询，避免 UI 与结果集不一致。
    setQuery(EMPTY_SEARCH_FORM.query);
    setSubject(EMPTY_SEARCH_FORM.subject);
    setStage(EMPTY_SEARCH_FORM.stage);
    setGrade(EMPTY_SEARCH_FORM.grade);
    setQuestionType(EMPTY_SEARCH_FORM.questionType);
    setHasAnswer(EMPTY_SEARCH_FORM.hasAnswer);
    setSourceYear(EMPTY_SEARCH_FORM.sourceYear);
    setSourceRegion(EMPTY_SEARCH_FORM.sourceRegion);
    setLicenseType(EMPTY_SEARCH_FORM.licenseType);
    setTopicId(EMPTY_SEARCH_FORM.topicId);
    setDifficulty(EMPTY_SEARCH_FORM.difficulty);
    setContentStatus(EMPTY_SEARCH_FORM.contentStatus);
    setMetadataStatus(EMPTY_SEARCH_FORM.metadataStatus);
    setSortMode(EMPTY_SEARCH_FORM.sortMode);
    setPageSize(EMPTY_SEARCH_FORM.pageSize);
    void doSearch(1, EMPTY_SEARCH_FORM);
  };

  const toggleExpanded = (id: string) => {
    // 展开卡片时顺手加载详情，选项/解析/来源都来自详情接口。
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
    void ensureDetail(id);
  };

  return (
    <main className="min-h-screen bg-slate-50/50 p-8 relative overflow-hidden">
      {/* Background ambient blobs */}
      <div className="absolute top-[-10%] right-[-5%] w-[40%] h-[40%] rounded-full bg-[var(--color-gemini-blue)] opacity-[0.03] blur-[100px] pointer-events-none" />
      <div className="absolute top-[30%] left-[-10%] w-[30%] h-[40%] rounded-full bg-[var(--color-gemini-purple)] opacity-[0.03] blur-[100px] pointer-events-none" />

      <div className="mx-auto max-w-7xl space-y-8 relative z-10">
        <header className="flex flex-wrap items-end justify-between gap-4 py-4">
          <div>
            <p className="text-sm font-semibold text-[var(--color-gemini-blue)] tracking-wider uppercase mb-1">
              题库工作台
            </p>
            <h1 className="text-3xl font-bold bg-clip-text text-transparent bg-gradient-to-r from-[var(--color-gemini-blue)] to-[var(--color-gemini-purple)] animate-gradient inline-block">题库浏览</h1>
            <p className="mt-2 text-slate-500 font-medium">
              检查正式入库题目的题干、答案、知识点、难度和来源信息；优先处理缺答案、未确认元数据和需复核内容。
            </p>
          </div>
          <Link
          href="/"
          className="rounded-full border border-slate-200 bg-white/70 backdrop-blur-md px-6 py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50 hover:text-blue-600 transition-colors shadow-sm hover:shadow-md"
        >
          ← 返回首页
        </Link>
        </header>

        <section className="grid gap-4 md:grid-cols-4">
          <div className="rounded-3xl bg-white/70 backdrop-blur-xl border border-slate-100 p-6 shadow-sm hover:shadow-md transition-shadow">
            <p className="text-sm font-medium text-slate-500">当前结果</p>
            <p className="mt-2 text-3xl font-bold bg-clip-text text-transparent bg-gradient-to-br from-slate-800 to-slate-500">{total}</p>
          </div>
          <div className="rounded-3xl bg-white/70 backdrop-blur-xl border border-slate-100 p-6 shadow-sm hover:shadow-md transition-shadow">
            <p className="text-sm font-medium text-slate-500">本页有答案</p>
            <p className="mt-2 text-3xl font-bold bg-clip-text text-transparent bg-gradient-to-br from-slate-800 to-slate-500">{facets.withAnswer}</p>
          </div>
          <div className="rounded-3xl bg-white/70 backdrop-blur-xl border border-slate-100 p-6 shadow-sm hover:shadow-md transition-shadow">
            <p className="text-sm font-medium text-slate-500">题型分布</p>
            <p className="mt-3 text-sm font-medium text-slate-600 leading-relaxed">
              {Array.from(facets.byType)
                .map(([k, v]) => `${TYPE_LABEL[k] || k} ${v}`)
                .join(" · ") || "-"}
            </p>
          </div>
          <div className="rounded-3xl bg-white/70 backdrop-blur-xl border border-slate-100 p-6 shadow-sm hover:shadow-md transition-shadow">
            <p className="text-sm font-medium text-slate-500">学科分布</p>
            <p className="mt-3 text-sm font-medium text-slate-600 leading-relaxed">
              {Array.from(facets.bySubject)
                .map(([k, v]) => `${getSubjectLabel(k)} ${v}`)
                .join(" · ") || "-"}
            </p>
          </div>
        </section>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void doSearch(1);
          }}
          className="rounded-[2rem] border border-slate-100 bg-white/80 backdrop-blur-md p-6 shadow-sm"
        >
          <div className="grid gap-3 lg:grid-cols-[1.5fr_repeat(4,minmax(120px,1fr))]">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="搜索关键词..."
              className="rounded-xl border px-4 py-2"
            />
            <select
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部学科</option>
              <option value="math">数学</option>
              <option value="physics">物理</option>
              <option value="chemistry">化学</option>
            </select>
            <select
              value={stage}
              onChange={(e) => setStage(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部学段</option>
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
            <input
              value={grade}
              onChange={(e) => setGrade(e.target.value)}
              placeholder="年级，如 高一"
              className="rounded-xl border px-3 py-2"
            />
            <select
              value={questionType}
              onChange={(e) => setQuestionType(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部题型</option>
              <option value="choice">选择题</option>
              <option value="fill_blank">填空题</option>
              <option value="subjective">解答题</option>
              <option value="proof">证明题</option>
            </select>
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-[repeat(6,minmax(120px,1fr))]">
            <select
              value={topicId}
              onChange={(e) => setTopicId(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部知识点</option>
              {topics.map((topic) => (
                <option key={topic.id} value={topic.id}>
                  {topic.chapter} · {topic.name}
                </option>
              ))}
            </select>
            <select
              value={difficulty}
              onChange={(e) => setDifficulty(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部难度</option>
              <option value="1">基础</option>
              <option value="2">中等</option>
              <option value="3">拔高</option>
            </select>
            <select
              value={contentStatus}
              onChange={(e) => setContentStatus(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部内容状态</option>
              <option value="published">已发布</option>
              <option value="ready">可入库</option>
              <option value="needs_review">需修题</option>
            </select>
            <select
              value={metadataStatus}
              onChange={(e) => setMetadataStatus(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部元数据状态</option>
              <option value="confirmed">已确认</option>
              <option value="suggested">有建议</option>
              <option value="failed">失败</option>
              <option value="skipped">已跳过</option>
              <option value="pending">待处理</option>
            </select>
            <select
              value={hasAnswer}
              onChange={(e) => setHasAnswer(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">答案不限</option>
              <option value="true">有答案</option>
              <option value="false">无答案</option>
            </select>
            <input
              value={sourceYear}
              onChange={(e) =>
                setSourceYear(e.target.value.replace(/\D/g, "").slice(0, 4))
              }
              placeholder="来源年份"
              className="rounded-xl border px-3 py-2"
            />
            <input
              value={sourceRegion}
              onChange={(e) => setSourceRegion(e.target.value)}
              placeholder="来源地区"
              className="rounded-xl border px-3 py-2"
            />
            <select
              value={licenseType}
              onChange={(e) => setLicenseType(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="">全部授权</option>
              <option value="self">自有</option>
              <option value="adapted">改编</option>
              <option value="reference">引用</option>
            </select>
            <select
              value={sortMode}
              onChange={(e) => setSortMode(e.target.value)}
              className="rounded-xl border px-3 py-2"
            >
              <option value="newest">最新优先</option>
              <option value="oldest">最早优先</option>
              <option value="answer_first">有答案优先</option>
            </select>
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-[repeat(3,minmax(120px,1fr))]">
            <select
              value={pageSize}
              onChange={(e) => setPageSize(Number(e.target.value))}
              className="rounded-xl border px-3 py-2"
            >
              <option value={20}>20/页</option>
              <option value={50}>50/页</option>
              <option value={100}>100/页</option>
            </select>
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2 text-sm">
            <button
              type="submit"
              className="rounded-full bg-blue-600 px-5 py-2 font-medium text-white hover:bg-blue-700"
            >
              搜索
            </button>
            <button
              type="button"
              onClick={() => setViewMode("cards")}
              className={`rounded-full px-3 py-1 ${viewMode === "cards" ? "bg-blue-600 text-white" : "bg-slate-100"}`}
            >
              卡片视图
            </button>
            <button
              type="button"
              onClick={() => setViewMode("table")}
              className={`rounded-full px-3 py-1 ${viewMode === "table" ? "bg-blue-600 text-white" : "bg-slate-100"}`}
            >
              表格视图
            </button>
            <button
              type="button"
              onClick={() => {
                setHasAnswer("false");
                void doSearch(1, { hasAnswer: "false" });
              }}
              className="rounded-full bg-amber-100 px-3 py-1 text-amber-800"
            >
              只看缺答案
            </button>
            <button
              type="button"
              onClick={resetSearch}
              className="rounded-full bg-slate-100 px-3 py-1"
            >
              重置筛选
            </button>
          </div>
          {error && (
            <div className="mt-3 rounded-xl bg-red-50 p-3 text-sm text-red-700">
              {error}
            </div>
          )}
        </form>

        <div className="grid gap-6 xl:grid-cols-[1.2fr_0.8fr]">
          <section className="space-y-4">
            <div className="text-sm text-slate-500">
              {loading ? "加载数据库内容中..." : `共 ${total} 条结果`}
            </div>
            {viewMode === "table" ? (
              <div className="overflow-hidden rounded-2xl border bg-white">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-100 text-slate-500">
                    <tr>
                      <th className="p-3">题型</th>
                      <th className="p-3">题干</th>
                      <th className="p-3">答案</th>
                      <th className="p-3">版本</th>
                    </tr>
                  </thead>
                  <tbody>
                    {loading ? (
                      Array.from({ length: 5 }).map((_, i) => (
                        <tr key={`sk-tbl-${i}`} className="border-t">
                          <td className="p-3"><Skeleton className="h-5 w-16" /></td>
                          <td className="p-3"><Skeleton className="h-5 w-full" /></td>
                          <td className="p-3"><Skeleton className="h-5 w-32" /></td>
                          <td className="p-3"><Skeleton className="h-5 w-8" /></td>
                        </tr>
                      ))
                    ) : results.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="p-8 text-center text-slate-500">暂无题目</td>
                      </tr>
                    ) : (
                      results.map((q) => (
                      <tr
                        key={q.question_id}
                        onClick={() => setSelectedId(q.question_id)}
                        className="cursor-pointer border-t hover:bg-blue-50"
                      >
                        <td className="p-3">
                          {TYPE_LABEL[q.question_type] || q.question_type}
                        </td>
                        <td className="p-3">
                          <LatexRenderer text={q.stem_text} fileId={q.source_file_id} />
                          <div className="mt-2 flex flex-wrap gap-2">
                            <span className={`rounded-full px-2 py-1 text-xs ${getContentStatusTone(q.content_status)}`}>
                              内容 {getStatusLabel("content", q.content_status)}
                            </span>
                            <span className={`rounded-full px-2 py-1 text-xs ${getMetadataStatusTone(q.metadata_status)}`}>
                              元数据 {getStatusLabel("metadata", q.metadata_status)}
                            </span>
                            <span className="rounded-full bg-violet-100 px-2 py-1 text-xs text-violet-700">
                              {getTopicText(q)}
                            </span>
                          </div>
                        </td>
                        <td className="p-3">{getAnswerPreview(q.answer_text)}</td>
                        <td className="p-3">{q.version}</td>
                      </tr>
                    )))}
                  </tbody>
                </table>
              </div>
            ) : loading ? (
              <div className="grid gap-4 sm:grid-cols-2">
                {Array.from({ length: 4 }).map((_, i) => (
                  <Skeleton key={`sk-crd-${i}`} className="h-[200px] w-full" />
                ))}
              </div>
            ) : results.length === 0 ? (
              <div className="p-8 text-center text-slate-500 border rounded-2xl bg-white/50">暂无题目</div>
            ) : (
              <div className="grid gap-4 sm:grid-cols-2">
                {results.map((q) => {
                const detail = details[q.question_id];
                const detailError = detailErrors[q.question_id];
                const isExpanded = expanded.has(q.question_id);
                return (
                  <article
                    key={q.question_id}
                    onClick={() => setSelectedId(q.question_id)}
                    className={`cursor-pointer rounded-2xl border bg-white p-5 shadow-sm transition hover:shadow-md ${selectedId === q.question_id ? "ring-2 ring-blue-400" : ""}`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="flex flex-wrap gap-2">
                        <span className="rounded-full bg-blue-100 px-2 py-1 text-xs text-blue-800">
                          {TYPE_LABEL[q.question_type] || q.question_type}
                        </span>
                        <span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-600">
                          {getSubjectLabel(q.subject)}
                        </span>
                        {detail?.quality_status && (
                          <span className={`rounded-full px-2 py-1 text-xs ${getQualityStatusTone(detail.quality_status)}`}>
                            {getStatusLabel("quality", detail.quality_status)}
                          </span>
                        )}
                        <span className={`rounded-full px-2 py-1 text-xs ${getContentStatusTone(q.content_status)}`}>
                          内容 {getStatusLabel("content", q.content_status)}
                        </span>
                        <span className={`rounded-full px-2 py-1 text-xs ${getMetadataStatusTone(q.metadata_status)}`}>
                          元数据 {getStatusLabel("metadata", q.metadata_status)}
                        </span>
                        {(q.knowledge_points?.[0] || q.difficulty_label) && (
                          <span className="rounded-full bg-violet-100 px-2 py-1 text-xs text-violet-700">
                            {getTopicText(q)}
                          </span>
                        )}
                      </div>
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelectedId(q.question_id);
                        }}
                        className="text-sm text-blue-700 hover:underline"
                      >
                        查看完整详情
                      </button>
                    </div>
                    <div className="mt-3 text-slate-900">
                      {renderHighlightedText(q.stem_text, query, q.source_file_id)}
                    </div>
                    {q.question_type === "choice" && q.options_json && (
                      <div className="mt-3 grid gap-1 text-sm text-slate-700 sm:grid-cols-2">
                        {Object.entries(q.options_json).map(([key, value]) => (
                          <div key={key} className="rounded bg-slate-50 px-2 py-1">
                            <LatexRenderer text={`${key}. ${value}`} fileId={q.source_file_id ?? undefined} />
                          </div>
                        ))}
                      </div>
                    )}
                    {q.answer_text && (
                      <div className="mt-3 text-sm text-slate-600">
                        <span className="font-medium">答案: </span>
                        <LatexRenderer text={q.answer_text} fileId={q.source_file_id ?? undefined} />
                      </div>
                    )}
                    <button
                      onClick={(e) => {
                        e.stopPropagation();
                        toggleExpanded(q.question_id);
                      }}
                      className="mt-3 text-sm text-blue-700 hover:underline"
                    >
                      {isExpanded ? "收起扩展信息" : "展开选项/解析/来源"}
                    </button>
                    {isExpanded && (
                      <div className="mt-4 grid gap-3 md:grid-cols-2">
                        <FieldBlock label="选项">
                          {q.options_json
                            ? Object.entries(q.options_json).map(
                                ([key, value]) => (
                                  <p key={key}>
                                    {key}. {value}
                                  </p>
                                ),
                              )
                            : "-"}
                        </FieldBlock>
                        <FieldBlock label="解析">
                          {detailError ? (
                            <span className="text-red-600">
                              详情加载失败：{detailError}
                            </span>
                          ) : detail?.solution_text ? (
                            <LatexRenderer text={detail.solution_text} fileId={q.source_file_id ?? undefined} />
                          ) : detail ? (
                            "-"
                          ) : (
                            "详情加载中..."
                          )}
                        </FieldBlock>
                        <FieldBlock label="来源">
                          文件 {q.source_file_id || "-"}
                          <br />
                          草稿 {detail?.source_draft_id || "-"}
                        </FieldBlock>
                        <FieldBlock label="审计">
                          内容 {getStatusLabel("content", q.content_status)}
                          <br />
                          元数据 {getStatusLabel("metadata", q.metadata_status)}
                          <br />
                          版本 {q.version}
                          <br />
                          更新{" "}
                          {detail?.updated_at
                            ? new Date(detail.updated_at).toLocaleString()
                            : "-"}
                        </FieldBlock>
                        <FieldBlock label="知识点与难度">
                          {(detail?.knowledge_points || [])
                            .map((item) => item.name)
                            .join("、") || "-"}
                          <br />
                          {detail?.difficulty_label || "-"}
                          {detail?.difficulty_score != null
                            ? ` · ${detail.difficulty_score}分`
                            : ""}
                          <br />
                          {getMetadataHint(detail?.metadata_status)}
                        </FieldBlock>
                      </div>
                    )}
                  </article>
                );
              })}
              </div>
            )}
            {total > pageSize && (
              <div className="flex justify-center gap-2 pt-4">
                <button
                  onClick={() => void doSearch(Math.max(1, page - 1))}
                  disabled={page <= 1}
                  className="rounded-lg border bg-white px-3 py-1 disabled:opacity-50"
                >
                  上一页
                </button>
                <span className="px-3 py-1 text-sm">第 {page} 页</span>
                <button
                  onClick={() => void doSearch(page + 1)}
                  disabled={page * pageSize >= total}
                  className="rounded-lg border bg-white px-3 py-1 disabled:opacity-50"
                >
                  下一页
                </button>
              </div>
            )}
          </section>

          <aside className="sticky top-8 h-fit rounded-3xl border bg-white p-6 shadow-sm">
            <h2 className="text-xl font-semibold">完整详情面板</h2>
            {selected ? (
              <div className="mt-4 space-y-3">
                <div className="flex flex-wrap gap-2">
                  <span className={`rounded-full px-2 py-1 text-xs ${getQualityStatusTone(selected.quality_status)}`}>
                    {getStatusLabel("quality", selected.quality_status)}
                  </span>
                  <span className={`rounded-full px-2 py-1 text-xs ${getContentStatusTone(selected.content_status)}`}>
                    内容 {getStatusLabel("content", selected.content_status)}
                  </span>
                  <span className={`rounded-full px-2 py-1 text-xs ${getMetadataStatusTone(selected.metadata_status)}`}>
                    元数据 {getStatusLabel("metadata", selected.metadata_status)}
                  </span>
                </div>
                <FieldBlock label="题干">
                  <LatexRenderer text={selected.stem_text} fileId={selected.source_file_id} />
                </FieldBlock>
                <FieldBlock label="答案">
                  {selected.answer_text ? (
                    <LatexRenderer text={selected.answer_text} fileId={selected.source_file_id} />
                  ) : (
                    "-"
                  )}
                </FieldBlock>
                <FieldBlock label="解析">
                  {selected.solution_text ? (
                    <LatexRenderer text={selected.solution_text} fileId={selected.source_file_id} />
                  ) : (
                    "-"
                  )}
                </FieldBlock>
                <FieldBlock label="选项">
                  {selected.options_json && Object.keys(selected.options_json).length > 0
                    ? Object.entries(selected.options_json).map(([key, value]) => (
                        <p key={key} className="mb-1">
                          <span className="font-medium">{key}. </span>
                          {value}
                        </p>
                      ))
                    : "-"}
                </FieldBlock>
                <FieldBlock label="知识点与难度">
                  <p>{getTopicText(selected)}</p>
                  {selected.knowledge_points && selected.knowledge_points.length > 1 && (
                    <p className="mt-2 text-xs text-slate-500">
                      关联知识点：
                      {selected.knowledge_points.map((item) => item.name).join("、")}
                    </p>
                  )}
                  {(selected.difficulty_score != null || selected.difficulty || selected.difficulty_meta) && (
                    <div className="mt-2 rounded bg-slate-50 p-2 text-xs text-slate-600">
                      <p>
                        难度等级：{selected.difficulty_label || "-"}
                        {selected.difficulty != null ? `（${selected.difficulty}级）` : ""}
                      </p>
                      {selected.difficulty_score != null && <p>难度分：{selected.difficulty_score}</p>}
                    </div>
                  )}
                  {getDifficultyEvidence(selected.difficulty_meta).length > 0 && (
                    <div className="mt-2 text-xs text-slate-500">
                      评分依据：
                      <ul className="mt-1 list-disc space-y-1 pl-5">
                        {getDifficultyEvidence(selected.difficulty_meta).map(([key, value]) => (
                          <li key={key}>
                            {getDifficultyEvidenceLabel(key)}：{value}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  <p className="mt-2 text-xs text-slate-500">
                    {getMetadataHint(selected.metadata_status)}
                  </p>
                </FieldBlock>
                <FieldBlock label="入库状态">
                  <p>{getContentHint(selected.content_status)}</p>
                  <p className="mt-1 text-xs text-slate-500">
                    分类状态：{getStatusLabel("classification", selected.classification_status)}
                  </p>
                  <p className="mt-1 text-xs text-slate-500">
                    题目版本：{selected.version}；更新时间：
                    {selected.updated_at ? new Date(selected.updated_at).toLocaleString() : "-"}
                  </p>
                </FieldBlock>
                <FieldBlock label="来源">
                  <p>文件：{selected.source_file_id || "-"}</p>
                  <p>草稿：{selected.source_draft_id || "-"}</p>
                  <p>学科：{getSubjectLabel(selected.subject)}</p>
                  <p>
                    学段/年级：
                    {[selected.stage, selected.grade].filter(Boolean).join(" · ") || "-"}
                  </p>
                  <p>授权：{selected.license_type || "-"}</p>
                  {selected.source_pages && selected.source_pages.length > 0 && (
                    <p className="mt-1 text-xs text-slate-500">
                      页码信息：{formatSourcePages(selected.source_pages)}
                    </p>
                  )}
                  {selected.figures && selected.figures.length > 0 && (
                    <p className="mt-1 text-xs text-slate-500">
                      附图：{selected.figures.join("、")}
                    </p>
                  )}
                </FieldBlock>
              </div>
            ) : selectedId && detailErrors[selectedId] ? (
              <p className="mt-4 text-sm text-red-600">详情加载失败：{detailErrors[selectedId]}</p>
            ) : selectedId ? (
              <p className="mt-4 text-sm text-slate-500">详情加载中...</p>
            ) : (
              <p className="mt-4 text-sm text-slate-500">
                请选择一道题查看数据库完整内容。
              </p>
            )}
          </aside>
        </div>
      </div>
    </main>
  );
}
