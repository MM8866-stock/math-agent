-- 2026-12-10 公开标准 API 价格快照。目录由版本化迁移发布，运行时不联网、不读用户配置。
-- 原币 / 百万 Token，采用普通未缓存输入和文本输出；下一次改价使用新迁移和新快照日期。
CREATE FUNCTION model_api_catalog_date() RETURNS date
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$ SELECT DATE '2026-12-10' $$;

CREATE FUNCTION deepseek_api_peak_multiplier(started_at timestamptz) RETURNS integer
LANGUAGE sql STABLE STRICT PARALLEL SAFE AS $$
    -- 官方高峰：北京时间周一至五 09–12、14–18，节假日除外；周末调休上班仍按周末。
    -- 国务院公布的放假区间（右端不含）：
    -- https://www.gov.cn/zhengce/content/202511/content_7047090.htm
    -- https://www.gov.cn/zhengce/zhengceku/202611/content_7085102.htm
    SELECT CASE
        WHEN extract(isodow FROM t) > 5 OR NOT (
            (t::time >= time '09:00' AND t::time < time '12:00') OR
            (t::time >= time '14:00' AND t::time < time '18:00')
        ) THEN 1
        WHEN t::date < DATE '2026-01-01' OR t::date >= DATE '2028-01-01' THEN NULL
        WHEN t::date <@ '{
            [2026-01-01,2026-01-04),[2026-02-15,2026-02-24),[2026-04-04,2026-04-07),
            [2026-05-01,2026-05-06),[2026-06-19,2026-06-22),[2026-09-25,2026-09-28),[2026-10-01,2026-10-08),
            [2027-01-01,2027-01-04),[2027-02-05,2027-02-14),[2027-04-03,2027-04-06),
            [2027-05-01,2027-05-06),[2027-06-09,2027-06-10),[2027-09-15,2027-09-16),[2027-10-01,2027-10-08)
        }'::datemultirange THEN 1
        ELSE 2 END
    FROM (SELECT started_at AT TIME ZONE 'Asia/Shanghai' AS t) local_time
$$;

CREATE FUNCTION model_api_default_rate(wire_model text, n_input bigint, started_at timestamptz)
RETURNS TABLE (
    canonical_model text, source_name text, source_url text, currency text,
    input_price numeric, output_price numeric, cny_per_unit numeric, fx_date date,
    catalog_date date, tier_note text
) LANGUAGE sql STABLE PARALLEL SAFE AS $$
    WITH source(name, currency, url) AS (VALUES
        ('OpenAI', 'USD', 'https://developers.openai.com/api/docs/pricing'),
        ('Anthropic', 'USD', 'https://platform.claude.com/docs/en/about-claude/pricing'),
        ('Google', 'USD', 'https://ai.google.dev/gemini-api/docs/pricing'),
        ('Google Vertex AI', 'USD', 'https://cloud.google.com/vertex-ai/generative-ai/pricing'),
        ('DeepSeek', 'CNY', 'https://api-docs.deepseek.com/zh-cn/quick_start/pricing/'),
        ('阿里云百炼（北京）', 'CNY', 'https://help.aliyun.com/zh/model-studio/model-pricing'),
        ('硅基流动（中国）', 'CNY', 'https://www.siliconflow.cn/pricing')
    ), fixed(id, vendor, pin, pout) AS (VALUES
        ('gpt-5.4-mini', 'OpenAI', 0.75, 4.50), ('gpt-5.4-nano', 'OpenAI', 0.20, 1.25),
        ('gpt-5.2', 'OpenAI', 1.75, 14), ('gpt-5.2-pro', 'OpenAI', 21, 168),
        ('gpt-5.1', 'OpenAI', 1.25, 10), ('gpt-5', 'OpenAI', 1.25, 10),
        ('gpt-5-mini', 'OpenAI', 0.25, 2), ('gpt-5-nano', 'OpenAI', 0.05, 0.40),
        ('gpt-5-pro', 'OpenAI', 15, 120), ('gpt-4.1', 'OpenAI', 2, 8),
        ('gpt-4.1-mini', 'OpenAI', 0.4, 1.6), ('gpt-4o', 'OpenAI', 2.5, 10),
        ('gpt-4o-mini', 'OpenAI', 0.15, 0.60),
        ('text-embedding-3-small', 'OpenAI', 0.02, 0), ('text-embedding-3-large', 'OpenAI', 0.13, 0),
        ('claude-fable-5-2', 'Anthropic', 8, 40), ('claude-fable-5-1', 'Anthropic', 10, 50),
        ('claude-fable-5', 'Anthropic', 10, 50), ('claude-opus-5-5', 'Anthropic', 4, 20),
        ('claude-opus-5', 'Anthropic', 5, 25), ('claude-sonnet-5-5', 'Anthropic', 2, 10),
        ('claude-sonnet-5', 'Anthropic', 2, 10), ('claude-opus-4-6', 'Anthropic', 5, 25),
        ('claude-sonnet-4-6', 'Anthropic', 3, 15), ('claude-sonnet-4-5', 'Anthropic', 3, 15),
        ('claude-haiku-4-5', 'Anthropic', 1, 5),
        ('gemini-4-carbon', 'Google', 4, 20), ('gemini-4-neon', 'Google', 3, 15),
        ('gemini-4-hydrogen', 'Google', 1.50, 7.50), ('gemini-4-argon', 'Google', 4, 20),
        ('gemini-3.8-flash', 'Google', 0.75, 3.75), ('gemini-3.6-flash', 'Google', 0.75, 3.75),
        ('gemini-3.5-flash-lite', 'Google', 0.30, 2.50), ('gemini-3-flash-preview', 'Google', 0.50, 3),
        ('gemini-2.5-flash', 'Google Vertex AI', 0.30, 2.50), ('gemini-2.5-flash-lite', 'Google', 0.10, 0.40),
        ('deepseek-flash', 'DeepSeek', 1, 4), ('deepseek-v4-pro', 'DeepSeek', 4.5, 13.5),
        ('qwen4-max', '阿里云百炼（北京）', 10, 30), ('qwen3.8-max', '阿里云百炼（北京）', 12, 36),
        ('qwen3.8-27b', '阿里云百炼（北京）', 3, 12), ('qwen3.6-35b-a3b', '阿里云百炼（北京）', 1.8, 10.8),
        ('qwen/qwen3.8-27b', '硅基流动（中国）', 1.8, 14.4), ('qwen/qwen3.6-35b-a3b', '硅基流动（中国）', 1.6, 12.8),
        ('qwen/qwen3-embedding-8b', '硅基流动（中国）', 0.28, 0),
        ('qwen/qwen3-reranker-8b', '硅基流动（中国）', 0.28, 0),
        ('baai/bge-m3', '硅基流动（中国）', 0, 0), ('baai/bge-reranker-v2-m3', '硅基流动（中国）', 0, 0),
        ('deepseek-ai/deepseek-v4.1-flash', '硅基流动（中国）', 2, 8)
    ), card(id, vendor, pin, pout, threshold, long_pin, long_pout) AS (
        SELECT fixed.*, NULL::integer, NULL::numeric, NULL::numeric FROM fixed
        UNION ALL VALUES
        ('gpt-6.2-astra', 'OpenAI', 8, 40, 272000, 16, 60), ('gpt-6.2-sol', 'OpenAI', 2, 10, 272000, 4, 15),
        ('gpt-6-astra', 'OpenAI', 10, 50, 272000, 20, 75), ('gpt-6-sol', 'OpenAI', 2, 10, 272000, 4, 15),
        ('gpt-6.1-sol', 'OpenAI', 2, 10, 272000, 4, 15), ('gpt-6.1-terra', 'OpenAI', 1, 5, 272000, 2, 7.5),
        ('gpt-6-luna', 'OpenAI', 0.10, 0.50, 272000, 0.20, 0.75),
        ('gpt-5.6-sol', 'OpenAI', 5, 30, 272000, 10, 45), ('gpt-5.6-terra', 'OpenAI', 2, 12, 272000, 4, 18),
        ('gpt-5.6-luna', 'OpenAI', 0.20, 1.20, 272000, 0.40, 1.80),
        ('gpt-5.5', 'OpenAI', 5, 30, 272000, 10, 45), ('gpt-5.5-pro', 'OpenAI', 30, 180, 272000, 60, 270),
        ('gpt-5.4', 'OpenAI', 2.50, 15, 272000, 5, 22.50), ('gpt-5.4-pro', 'OpenAI', 30, 180, 272000, 60, 270),
        ('claude-haiku-5-5', 'Anthropic', 0.10, 0.50, 100000, 0.50, 2.50),
        ('gemini-3.1-pro-preview', 'Google', 2, 12, 200000, 4, 18),
        ('gemini-2.5-pro', 'Google Vertex AI', 1.25, 10, 200000, 2.5, 15)
    ), routed AS (
        -- 只剥离已知路由标记，随后精确匹配。保留托管平台的命名空间及独立价目。
        SELECT regexp_replace(lower(trim(wire_model)), '^(global:|cn:|codex-aeon/|cline-pass/|models/|openai/|anthropic/|google/)', '') AS name
    ), resolved AS (
        SELECT CASE
            WHEN name IN ('deepseek-v4.1-flash', 'deepseek-v4.1-flash-1017', 'deepseek-v4.1-flash-sg',
                          'deepseek-v4-flash', 'deepseek-v4-flash-vision-exp') THEN 'deepseek-flash'
            WHEN name = 'deepseek-v4-pro-0813' THEN 'deepseek-v4-pro'
            WHEN name = 'claude-sonnet-4-5-20250929' THEN 'claude-sonnet-4-5'
            WHEN name = 'claude-haiku-4-5-20251001' THEN 'claude-haiku-4-5'
            WHEN name = 'qwen3.8-max-0902' THEN 'qwen3.8-max'
            ELSE name END AS id FROM routed
    ), selected AS (
        SELECT c.*, CASE
            WHEN vendor = 'DeepSeek' THEN deepseek_api_peak_multiplier(started_at)
            WHEN c.id IN ('gemini-3.8-flash','gemini-3.6-flash')
                 AND started_at >= timestamptz '2027-01-01 00:00:00+00' THEN 2
            ELSE 1 END AS multiplier
        FROM card c JOIN resolved USING (id)
        WHERE c.threshold IS NULL OR n_input IS NOT NULL
    )
    SELECT c.id, s.name, s.url, s.currency,
        (CASE WHEN n_input > c.threshold THEN long_pin ELSE pin END) * multiplier,
        (CASE WHEN n_input > c.threshold THEN long_pout ELSE pout END) * multiplier,
        -- ECB 2026-12-09: 1 EUR = 7.2617 CNY = 1.0880 USD。固定快照，六位小数。
        CASE WHEN s.currency = 'USD' THEN round(7.2617 / 1.0880, 6) ELSE 1 END,
        CASE WHEN s.currency = 'USD' THEN DATE '2026-12-09' END,
        model_api_catalog_date(),
        CASE WHEN threshold IS NOT NULL THEN '单次输入超过 ' || threshold || ' Token 时，整次按长上下文价 ' ||
                           long_pin::text || ' / ' || long_pout::text || ' ' || s.currency || ' 计算'
             WHEN vendor = 'DeepSeek' THEN '按北京时间区分高峰和空闲时段'
             WHEN c.id IN ('gemini-3.8-flash','gemini-3.6-flash') THEN '2027-01-01 UTC 起输入及输出单价翻倍'
        END
    FROM selected c JOIN source s ON s.name = c.vendor WHERE multiplier IS NOT NULL
$$;

CREATE OR REPLACE FUNCTION estimate_model_call_cost(a model_call_attempts) RETURNS bigint
LANGUAGE sql STABLE AS $$
    WITH kind AS (
        SELECT a.operation = 'production_embedding' OR (
            a.operation IN ('binding_test','provider_test') AND a.purpose = 'question_embedding'
        ) AS input_only
    ), units AS (
        SELECT CASE WHEN input_only AND COALESCE(a.output_tokens, 0) = 0
                    THEN COALESCE(a.input_tokens, a.token_usage) ELSE a.input_tokens END AS n_in,
               CASE WHEN input_only THEN COALESCE(a.output_tokens, 0) ELSE a.output_tokens END AS n_out
        FROM kind
    ), amount AS (
        -- 每百万 Token 的原币单价乘以 Token 数，再折成人民币微元；只在最后一步向上取整。
        SELECT ceil((coalesce(n_in, 0)::numeric * r.input_price +
                     coalesce(n_out, 0)::numeric * r.output_price) * r.cny_per_unit) AS micros
        FROM units CROSS JOIN LATERAL model_api_default_rate(a.model, n_in, a.created_at) r
        WHERE (n_in IS NOT NULL OR r.input_price = 0) AND (n_out IS NOT NULL OR r.output_price = 0)
          AND (a.input_tokens IS NOT NULL OR a.output_tokens IS NOT NULL OR a.token_usage IS NOT NULL)
    )
    SELECT micros::bigint FROM amount WHERE micros BETWEEN 0 AND 9223372036854775807
$$;

CREATE OR REPLACE FUNCTION set_model_call_cost_on_insert() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.cost_micros IS NULL THEN
        NEW.cost_micros := estimate_model_call_cost(NEW);
        NEW.cost_catalog_date := CASE WHEN NEW.cost_micros IS NOT NULL THEN model_api_catalog_date() END;
    ELSIF NEW.cost_catalog_date IS NOT NULL AND (
        NEW.cost_catalog_date <> model_api_catalog_date() OR
        NEW.cost_micros IS DISTINCT FROM estimate_model_call_cost(NEW)
    ) THEN
        RAISE EXCEPTION 'model call price does not match the catalog';
    END IF;
    RETURN NEW;
END
$$;

-- 导入已有金额时仍保留原值，但调用方不能伪造系统目录日期或系统估算金额。
DROP TRIGGER trg_model_call_estimate_cost ON model_call_attempts;
CREATE TRIGGER trg_model_call_estimate_cost BEFORE INSERT ON model_call_attempts
FOR EACH ROW EXECUTE FUNCTION set_model_call_cost_on_insert();

CREATE OR REPLACE FUNCTION model_call_attempts_guard_price_backfill() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF to_regrole('math_agent_audit_maintenance') IS NOT NULL AND current_user = 'math_agent_audit_maintenance' THEN
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.cost_micros IS NULL AND NEW.cost_micros IS NOT NULL
       AND NEW.cost_catalog_date = model_api_catalog_date()
       AND NEW.cost_micros = estimate_model_call_cost(OLD)
       AND (to_jsonb(NEW) - 'cost_micros' - 'cost_catalog_date') = (to_jsonb(OLD) - 'cost_micros' - 'cost_catalog_date') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'model audit records are append-only';
END
$$;
