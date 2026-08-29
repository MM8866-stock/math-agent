-- 题库覆盖盘点(只读),服务于《高中数学讲义生成Agent实施计划》阶段 0 前置决策。
-- 用法: psql "$DATABASE_URL_SYNC" -f scripts/question-bank-inventory.sql

\echo '== 总量与质量状态 =='
SELECT quality_status, count(*) FROM questions GROUP BY quality_status;

\echo '== 结构题型分布 =='
SELECT question_type, count(*) FROM questions GROUP BY question_type ORDER BY count(*) DESC;

\echo '== 学段/年级分布 =='
SELECT COALESCE(stage, '(空)') AS stage, COALESCE(grade, '(空)') AS grade, count(*)
FROM questions GROUP BY 1, 2 ORDER BY count(*) DESC LIMIT 15;

\echo '== 知识点标注覆盖 =='
SELECT
  count(*) FILTER (WHERE knowledge_points IS NOT NULL
    AND knowledge_points::text NOT IN ('null', '[]', '{}')) AS kp_tagged,
  count(*) FILTER (WHERE knowledge_points IS NULL
    OR knowledge_points::text IN ('null', '[]', '{}')) AS kp_empty
FROM questions;

\echo '== 知识点标签 TOP30(讲义先行章节选定依据) =='
SELECT kp.value AS knowledge_point, count(*)
FROM questions q, LATERAL jsonb_array_elements_text(
  CASE jsonb_typeof(q.knowledge_points)
    WHEN 'array' THEN q.knowledge_points ELSE '[]'::jsonb END) AS kp(value)
GROUP BY kp.value ORDER BY count(*) DESC LIMIT 30;

\echo '== 难度分布 =='
SELECT COALESCE(difficulty_label, '(未标)') AS difficulty, count(*)
FROM questions GROUP BY 1 ORDER BY count(*) DESC;

\echo '== 图形题占比(讲义图形题策略依据) =='
SELECT
  count(*) FILTER (WHERE figures IS NOT NULL
    AND figures::text NOT IN ('null', '[]', '{}')) AS with_figures,
  count(*) FILTER (WHERE figures IS NULL
    OR figures::text IN ('null', '[]', '{}')) AS without_figures
FROM questions;

\echo '== 答案/解析完整度(讲义例题可用性依据) =='
SELECT
  count(*) FILTER (WHERE answer_text IS NOT NULL AND answer_text <> '') AS has_answer,
  count(*) FILTER (WHERE solution_text IS NOT NULL AND solution_text <> '') AS has_solution,
  count(*) AS total
FROM questions;
