"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Link from "next/link";
import LatexRenderer from "@/components/LatexRenderer";
import {
  searchQuestions,
  getQuestionDetail,
  listTopics,
  type QuestionDetail,
  type QuestionSummary,
  type TopicItem,
} from "@/lib/api";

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
  sortMode: string;
  pageSize: number;
};

const EMPTY_SEARCH_FORM: SearchFormState = {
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
  sortMode: "newest",
  pageSize: 100,
};

const TYPE_LABEL: Record<string, string> = {
  choice: "选择题",
  fill_blank: "填空题",
  subjective: "解答题",
  proof: "证明题",
};

function renderHighlightedText(text: string, keyword: string) {
  const trimmedKeyword = keyword.trim();
  if (!trimmedKeyword) return text;

  const escapedKeyword = trimmedKeyword.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const keywordPattern = new RegExp(`(${escapedKeyword})`, "gi");
  const parts = text.split(keywordPattern);

  return parts.map((part, index) => {
    if (part.toLocaleLowerCase() !== trimmedKeyword.toLocaleLowerCase()) {
      return <React.Fragment key={`${part}-${index}`}>{part}</React.Fragment>;
    }

    return (
      <mark key={`${part}-${index}`} className="rounded bg-yellow-200 px-1">
        {part}
      </mark>
    );
  });
}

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
  const [sortMode, setSortMode] = useState("newest");
  const [topics, setTopics] = useState<TopicItem[]>([]);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(100);
  const [total, setTotal] = useState(0);
  const [results, setResults] = useState<QuestionSummary[]>([]);
  const [details, setDetails] = useState<Record<string, QuestionDetail>>({});
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [viewMode, setViewMode] = useState<ViewMode>("cards");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const didInitialSearch = useRef(false);

  const doSearch = useCallback(
    async (nextPage = page, overrides: Partial<SearchFormState> = {}) => {
      const form: SearchFormState = {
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
        sortMode,
        pageSize,
        ...overrides,
      };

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
          page: nextPage,
          page_size: form.pageSize,
        });
        const sortedItems = [...res.items].sort((a, b) => {
          if (form.sortMode === "oldest")
            return (
              new Date(a.created_at).getTime() -
              new Date(b.created_at).getTime()
            );
          if (form.sortMode === "answer_first")
            return (
              Number(Boolean(b.answer_text)) - Number(Boolean(a.answer_text))
            );
          return (
            new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
          );
        });
        setResults(sortedItems);
        setTotal(res.total);
        setPage(res.page);
        const detailPairs = await Promise.allSettled(
          sortedItems.map(
            async (item) =>
              [
                item.question_id,
                await getQuestionDetail(item.question_id),
              ] as const,
          ),
        );
        const detailMap: Record<string, QuestionDetail> = {};
        detailPairs.forEach((pair) => {
          if (pair.status === "fulfilled")
            detailMap[pair.value[0]] = pair.value[1];
        });
        setDetails(detailMap);
        setSelectedId(sortedItems[0]?.question_id ?? null);
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "题库查询失败，请稍后重试",
        );
      } finally {
        setLoading(false);
      }
    },
    [
      grade,
      hasAnswer,
      licenseType,
      page,
      pageSize,
      query,
      questionType,
      sortMode,
      sourceRegion,
      sourceYear,
      stage,
      subject,
      topicId,
      difficulty,
    ],
  );

  useEffect(() => {
    void listTopics("math")
      .then((res) => setTopics(res.chapters.flatMap((chapter) => chapter.topics)))
      .catch((err) => console.error("Failed to load topics:", err));
  }, []);

  useEffect(() => {
    if (didInitialSearch.current) return;
    didInitialSearch.current = true;
    const timer = window.setTimeout(() => {
      void doSearch(1);
    }, 0);
    return () => window.clearTimeout(timer);
  }, [doSearch]); // initial full database browse

  const selected = selectedId ? details[selectedId] : null;
  const facets = useMemo(() => {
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
    setSortMode(EMPTY_SEARCH_FORM.sortMode);
    setPageSize(EMPTY_SEARCH_FORM.pageSize);
    void doSearch(1, EMPTY_SEARCH_FORM);
  };

  const toggleExpanded = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <main className="min-h-screen bg-slate-50 p-8">
      <div className="mx-auto max-w-7xl space-y-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p className="text-sm font-semibold text-blue-600">
              Question Bank Explorer
            </p>
            <h1 className="text-3xl font-bold text-slate-950">题库浏览</h1>
            <p className="mt-2 text-slate-600">
              支持关键词、学段年级、题型、答案完整度、来源年份/地区/授权等组合筛选，并在右侧固定详情面板展示可审计元数据。
            </p>
          </div>
          <Link
            href="/"
            className="rounded-full border bg-white px-4 py-2 text-sm text-blue-700 hover:bg-blue-50"
          >
            ← 返回上传页
          </Link>
        </header>

        <section className="grid gap-4 md:grid-cols-4">
          <div className="rounded-2xl bg-white p-5 shadow-sm">
            <p className="text-sm text-slate-500">当前结果</p>
            <p className="mt-2 text-2xl font-bold">{total}</p>
          </div>
          <div className="rounded-2xl bg-white p-5 shadow-sm">
            <p className="text-sm text-slate-500">本页有答案</p>
            <p className="mt-2 text-2xl font-bold">{facets.withAnswer}</p>
          </div>
          <div className="rounded-2xl bg-white p-5 shadow-sm">
            <p className="text-sm text-slate-500">题型分布</p>
            <p className="mt-2 text-sm text-slate-700">
              {Array.from(facets.byType)
                .map(([k, v]) => `${TYPE_LABEL[k] || k} ${v}`)
                .join(" · ") || "-"}
            </p>
          </div>
          <div className="rounded-2xl bg-white p-5 shadow-sm">
            <p className="text-sm text-slate-500">学科分布</p>
            <p className="mt-2 text-sm text-slate-700">
              {Array.from(facets.bySubject)
                .map(([k, v]) => `${k} ${v}`)
                .join(" · ") || "-"}
            </p>
          </div>
        </section>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void doSearch(1);
          }}
          className="rounded-3xl border bg-white p-5 shadow-sm"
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
            <input
              value={licenseType}
              onChange={(e) => setLicenseType(e.target.value)}
              placeholder="授权类型"
              className="rounded-xl border px-3 py-2"
            />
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
              {loading
                ? "加载数据库内容中..."
                : `共 ${total} 条结果；已加载 ${Object.keys(details).length} 条详情`}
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
                    {results.map((q) => (
                      <tr
                        key={q.question_id}
                        onClick={() => setSelectedId(q.question_id)}
                        className="cursor-pointer border-t hover:bg-blue-50"
                      >
                        <td className="p-3">
                          {TYPE_LABEL[q.question_type] || q.question_type}
                        </td>
                        <td className="p-3">
                          <LatexRenderer text={q.stem_text} />
                        </td>
                        <td className="p-3">{q.answer_text || "-"}</td>
                        <td className="p-3">
                          {details[q.question_id]?.version ?? "-"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              results.map((q) => {
                const detail = details[q.question_id];
                const isExpanded = expanded.has(q.question_id);
                return (
                  <article
                    key={q.question_id}
                    className={`rounded-2xl border bg-white p-5 shadow-sm transition hover:shadow-md ${selectedId === q.question_id ? "ring-2 ring-blue-400" : ""}`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="flex flex-wrap gap-2">
                        <span className="rounded-full bg-blue-100 px-2 py-1 text-xs text-blue-800">
                          {TYPE_LABEL[q.question_type] || q.question_type}
                        </span>
                        <span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-600">
                          {q.subject}
                        </span>
                        {detail?.quality_status && (
                          <span className="rounded-full bg-emerald-100 px-2 py-1 text-xs text-emerald-700">
                            {detail.quality_status}
                          </span>
                        )}
                        {(q.knowledge_points?.[0] || q.difficulty_label) && (
                          <span className="rounded-full bg-violet-100 px-2 py-1 text-xs text-violet-700">
                            {q.knowledge_points?.[0]?.name || "未分类"} · {q.difficulty_label || "-"}
                            {q.difficulty_score != null ? ` ${q.difficulty_score}分` : ""}
                          </span>
                        )}
                      </div>
                      <button
                        onClick={() => setSelectedId(q.question_id)}
                        className="text-sm text-blue-700 hover:underline"
                      >
                        查看完整详情
                      </button>
                    </div>
                    <div className="mt-3 text-slate-900">
                      {renderHighlightedText(q.stem_text, query)}
                    </div>
                    {q.answer_text && (
                      <div className="mt-3 text-sm text-slate-600">
                        <span className="font-medium">答案: </span>
                        <LatexRenderer text={q.answer_text} />
                      </div>
                    )}
                    <button
                      onClick={() => toggleExpanded(q.question_id)}
                      className="mt-3 text-sm text-blue-700 hover:underline"
                    >
                      {isExpanded ? "收起扩展信息" : "展开选项/解析/来源"}
                    </button>
                    {isExpanded && (
                      <div className="mt-4 grid gap-3 md:grid-cols-2">
                        <FieldBlock label="选项">
                          {detail?.options_json
                            ? Object.entries(detail.options_json).map(
                                ([key, value]) => (
                                  <p key={key}>
                                    {key}. {value}
                                  </p>
                                ),
                              )
                            : "-"}
                        </FieldBlock>
                        <FieldBlock label="解析">
                          {detail?.solution_text ? (
                            <LatexRenderer text={detail.solution_text} />
                          ) : (
                            "-"
                          )}
                        </FieldBlock>
                        <FieldBlock label="来源">
                          文件 {q.source_file_id || "-"}
                          <br />
                          草稿 {detail?.source_draft_id || "-"}
                        </FieldBlock>
                        <FieldBlock label="审计">
                          版本 {detail?.version ?? "-"}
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
                        </FieldBlock>
                      </div>
                    )}
                  </article>
                );
              })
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
                <FieldBlock label="题干">
                  <LatexRenderer text={selected.stem_text} />
                </FieldBlock>
                <FieldBlock label="答案">
                  {selected.answer_text ? (
                    <LatexRenderer text={selected.answer_text} />
                  ) : (
                    "-"
                  )}
                </FieldBlock>
                <FieldBlock label="解析">
                  {selected.solution_text ? (
                    <LatexRenderer text={selected.solution_text} />
                  ) : (
                    "-"
                  )}
                </FieldBlock>
                <FieldBlock label="选项 JSON">
                  <pre className="overflow-auto text-xs">
                    {JSON.stringify(selected.options_json || {}, null, 2)}
                  </pre>
                </FieldBlock>
                <FieldBlock label="元数据">
                  <pre className="overflow-auto text-xs">
                    {JSON.stringify(
                      {
                        question_id: selected.question_id,
                        subject: selected.subject,
                        stage: selected.stage,
                        grade: selected.grade,
                        license_type: selected.license_type,
                        source_pages: selected.source_pages,
                        source_bbox: selected.source_bbox,
                        figures: selected.figures,
                        formulas: selected.formulas,
                        knowledge_points: selected.knowledge_points,
                        difficulty: selected.difficulty,
                        difficulty_score: selected.difficulty_score,
                        difficulty_label: selected.difficulty_label,
                        difficulty_meta: selected.difficulty_meta,
                        classification_status: selected.classification_status,
                        version: selected.version,
                        created_at: selected.created_at,
                        updated_at: selected.updated_at,
                      },
                      null,
                      2,
                    )}
                  </pre>
                </FieldBlock>
              </div>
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
