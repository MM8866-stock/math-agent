"""在 backend 运行 python -m app.services.knowledge_research.trial_gpt63
--main 主树路径 --provider 提供方名 --run。仅复用冻结输入和上一轮直接法，不重新抽样。
"""

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import sys
from types import SimpleNamespace

from dotenv import load_dotenv
import httpx
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from .family_trial import (
    DIR,
    GOLD,
    MANIFEST,
    MODEL,
    OUTPUT_CAP,
    Prompt,
    Trial,
    digest,
    pilot,
    read_journal,
    read_json,
    write_json,
)
from .trial_report import predictions

DEST = DIR.parent / "归类试跑_gpt63_20261223"
TARGET = "gpt-6.3-astra"


def frozen(prompt):
    items = read_json(DIR / "sample.json")
    manifest = read_json(MANIFEST)
    if (
        len(items) != 500
        or len(set(manifest)) != 500
        or [q["id"].split("/")[0] for q in items] != manifest
        or {q["id"] for q in items[:180]} != {q["id"] for q in read_json(GOLD)}
    ):
        raise ValueError("冻结样本不符")
    hashes = {
        q["id"]: digest(prompt.messages(q, "direct", prompt.topics)) for q in items
    }
    seen = set()
    for row in read_journal(DIR / "调用.jsonl"):
        if row["stage"] == "direct":
            if row["model"] != MODEL or hashes.get(row["id"]) != row["sha256"]:
                raise ValueError("上一轮直接法模型、题面或提示不符")
            seen.add(row["id"])
    if seen != hashes.keys():
        raise ValueError("上一轮直接法流水不完整")
    return items


class ResearchCall(SimpleNamespace):
    def __repr__(self):
        return f"ResearchCall(model={self.model_name!r}, revision={self.revision_id!r})"


def load_call(db, provider):
    from app.models import ModelProvider, ModelProviderRevision
    from app.models.model_provider_model import ModelProviderModel
    from app.services.imports.llm_question_split import _decrypt_headers, _decrypt_text

    if db.scalar(text("SHOW transaction_read_only")) != "on":
        raise RuntimeError("必须只读")
    rev, model = db.execute(
        select(ModelProviderRevision, ModelProviderModel)
        .select_from(ModelProvider)
        .join(
            ModelProviderRevision, ModelProviderRevision.provider_id == ModelProvider.id
        )
        .join(ModelProviderModel, ModelProviderModel.provider_id == ModelProvider.id)
        .where(
            ModelProvider.display_name == provider,
            ModelProvider.is_enabled,
            ModelProviderRevision.provider_version == ModelProvider.version,
            ModelProviderRevision.revoked_at.is_(None),
            ModelProviderModel.model_id == TARGET,
            ModelProviderModel.is_configured,
            ModelProviderModel.supports_images,
            ModelProviderModel.supports_chat,
        )
    ).one()
    if "medium" not in model.thinking_levels or model.max_output_tokens < OUTPUT_CAP:
        raise ValueError("模型能力不足")
    return ResearchCall(
        api_url=rev.api_base_url,
        api_key=_decrypt_text(rev.api_key_ciphertext),
        custom_headers=_decrypt_headers(rev.headers_ciphertext),
        api_style=rev.api_style,
        model_name=TARGET,
        provider_id=rev.provider_id,
        revision_id=rev.id,
        binding_id=None,
        temperature=0.0,
        top_p=1.0,
        max_output_tokens=OUTPUT_CAP,
        api_path="/chat/completions",
        timeout_seconds=120.0,
        default_thinking_level=model.default_thinking_level,
    )


def receipt(reply, style, prompt):
    from app.services.settings.usage_accounting import parse_usage

    usage = parse_usage(reply, style)
    details = reply.get("usage") or {}
    cached = (
        details.get("input_tokens_details")
        or details.get("prompt_tokens_details")
        or {}
    )
    result = dict(
        input=usage.input,
        output=usage.output,
        cached=cached.get("cached_tokens"),
        returned_model=reply.get("model"),
    )
    if reply.get("model") != TARGET:
        return result | {"status": "model_mismatch"}
    if not usage.input or not usage.output:
        return result | {"status": "missing_usage"}
    try:
        raw = reply["choices"][0]["message"]["content"]
        answer = prompt.parse(raw, "direct", prompt.topics)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        return result | {"status": type(exc).__name__}
    return result | {"result": answer, "status": "ok"}


class Comparison(Trial):
    async def direct(self, item, level):
        messages = self.prompt.messages(item, "direct", self.prompt.topics)
        history = self.history[item["id"], "direct"]
        if history and history[-1]["status"] == "ok":
            return
        for attempt in range(len(history) + 1, 4):
            if attempt > 1:
                await asyncio.sleep(2**attempt)
            at = datetime.now(timezone.utc)
            row = dict(
                id=item["id"],
                stage="direct",
                model=TARGET,
                attempt=attempt,
                revision=str(self.call.revision_id),
                thinking=level,
                at=at.isoformat(),
                sha256=digest(messages),
            )
            self.log(row)
            try:
                reply = await self.request(messages, level)
                row.update(receipt(reply, self.call.api_style, self.prompt))
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                row["status"] = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    row["http"] = exc.response.status_code
            row["end"] = datetime.now(timezone.utc).isoformat()
            self.log(row)
            self.rows.append(row)
            history.append(row)
            if row["status"] == "ok":
                return
            if row["status"] in {"missing_usage", "model_mismatch"} or row.get(
                "http"
            ) in (400, 401, 402, 403):
                raise ValueError("用量、模型或请求异常，请核对流水")

    async def compare(self, items):
        self.verify_history(items, set())
        first = {q["id"] for q in pilot(items)}
        levels = {
            q["id"]: self.call.default_thinking_level if q["id"] in first else "medium"
            for q in items
        }
        if any(
            r["revision"] != str(self.call.revision_id)
            or r["thinking"] != levels[r["id"]]
            for r in self.rows
        ):
            raise ValueError("提供方版本或思考档变化")
        queue = iter(items)
        stop = asyncio.Event()

        async def worker():
            for item in queue:
                if stop.is_set():
                    return
                try:
                    await self.direct(item, levels[item["id"]])
                except Exception:
                    stop.set()
                    raise

        # 先用冻结样本内的一题确认可用，成功的回执直接复用。
        await self.direct(items[0], levels[items[0]["id"]])
        if not predictions(self.rows, "direct"):
            raise ValueError("首题没有可用回执")
        results = await asyncio.gather(
            *(worker() for _ in range(10)), return_exceptions=True
        )
        if any(isinstance(x, BaseException) for x in results):
            raise ValueError("批次中止，核对流水")


def estimate_usd(rows):
    """标准短上下文 API 参考价。无回执的请求无法估价，缓存写入未单列。"""
    total = 0
    for row in rows:
        n, out = row.get("input"), row.get("output")
        if not n or not out:
            continue
        cached = row.get("cached") or 0
        if n > 272000 or not 0 <= cached <= n:
            raise ValueError("用量超出短上下文计价范围")
        total += 80 * (n - cached) + 4 * cached + 400 * out
    return total / 10_000_000


def summary(rows):
    start = min(r["at"] for r in rows)
    end = max(r["end"] for r in rows)
    return dict(
        模型=TARGET,
        开始=start,
        结束=end,
        耗时秒=(
            datetime.fromisoformat(end) - datetime.fromisoformat(start)
        ).total_seconds(),
        调用次数=len(rows),
        重试=sum(r["attempt"] > 1 for r in rows),
        状态=dict(Counter(r["status"] for r in rows)),
        无用量回执=sum(not r.get("input") or not r.get("output") for r in rows),
        输入=sum(r.get("input") or 0 for r in rows),
        已报告缓存输入=sum(r.get("cached") or 0 for r in rows),
        输出=sum(r.get("output") or 0 for r in rows),
        参考美元=estimate_usd(rows),
        计价说明="按已返回用量估算，标准短上下文每百万输入、缓存读取、输出分别为 8、0.4、40 美元。未单计缓存写入、无回执请求和供应商折扣。实际账单未知。",
        价格来源="https://developers.openai.com/api/docs/models/gpt-6.3-astra",
    )


def main(args):
    prompt = Prompt()
    items = frozen(prompt)
    if not args.run:
        sys.stdout.write("500 题直接法摘要全部匹配\n")
        return
    load_dotenv(args.main.resolve() / "backend/.env")
    from app.config import settings
    from app.services.settings.provider_gateway import ModelProviderHttpGateway

    engine = create_engine(
        settings.DATABASE_URL_SYNC,
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    sessions = sessionmaker(engine)
    try:
        with sessions() as db:
            call = load_call(db, args.provider)
        gateway = ModelProviderHttpGateway(
            runtime_session_factory=sessions, enable_fallback=False
        )
        gateway._call_record_session_factory = None
        DEST.mkdir(exist_ok=True)
        with (DEST / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            job = Comparison(engine, call, gateway, prompt, directory=DEST)
            asyncio.run(job.compare(items))
            write_json(DEST / "归类结果.json", predictions(job.rows, "direct"))
            write_json(DEST / "调用统计.json", summary(job.rows))
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path, required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--run", action="store_true")
    main(parser.parse_args())
