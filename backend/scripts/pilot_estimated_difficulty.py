"""One authorized, difficulty-only, at-most-30-request pilot. Defaults to read-only."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import subprocess
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession

if __name__ == "__main__":
    logging.disable(logging.CRITICAL)

try:
    from app.config import settings
    from app.database import AsyncSessionLocal, async_engine
    from app.llm.client import LlmClient
    from app.llm.config import resolve_model_config
    from app.llm.models import ANALYZER, LlmCompletion
    from app.models import MetadataCallReservation, Question, QuestionFigureReference, QuestionMetadataRun
    from app.services.metadata.application import save_model_assessment
    from app.services.metadata.budget import reserve_call, settle_call
    from app.services.metadata.catalog import RubricSeed, load_rubric_seed
    from app.services.metadata.difficulty_pilot import PROMPT_VERSION, pilot_messages, validate_pilot_levels
    from app.services.metadata.jobs import claim_run, create_run, finish_run
    from app.services.metadata.publishing import publish_rubric_seed
    from app.services.metadata.snapshot import build_question_snapshot, canonical_hash, resolve_course_scope
    from app.services.paper_composer.eligibility import explicit_high_school_math
    from app.services.paper_composer.estimated_difficulty import estimated_difficulty_basis, estimated_rubric
except Exception:
    if __name__ == "__main__":
        raise SystemExit("Pilot stopped: application_bootstrap_failed") from None
    raise

PILOT = "composer-estimated-pilot-v1"
MAX_QUESTIONS = 30
TYPES = ("choice", "subjective")
DEFAULT_SCOPE = "hs_required_plus_selective"
LOCK = int.from_bytes(hashlib.sha256(PILOT.encode()).digest()[:8], "big", signed=True)


@dataclass(frozen=True)
class Target:
    question_id: UUID
    version: int
    input_hash: str
    scope: str
    question_type: str


def candidate(question: Question) -> bool:
    return (
        explicit_high_school_math(question) and question.question_type in TYPES
        and question.current_difficulty_assessment_id is None
        and question.difficulty_review_status in (None, "unreviewed")
        and question.difficulty_score is None and question.difficulty_label is None
    )


async def has_figure(db: AsyncSession, question_id: UUID) -> bool:
    return bool(await db.scalar(select(exists().where(QuestionFigureReference.question_id == question_id))))


async def plan(db: AsyncSession, seed: RubricSeed, limit: int) -> list[Target]:
    questions = (await db.scalars(select(Question).where(Question.question_type.in_(TYPES)))).all()
    groups: dict[str, list[Target]] = {kind: [] for kind in TYPES}
    for question in sorted(questions, key=lambda q: hashlib.sha256(f"{PILOT}:{q.id}".encode()).digest()):
        if not candidate(question) or len(groups[question.question_type]) >= limit:
            continue
        if await has_figure(db, question.id):
            continue
        scope = await resolve_course_scope(db, question.id) or DEFAULT_SCOPE
        snapshot = await build_question_snapshot(db, question, course_scope=scope)
        if pilot_messages(snapshot.payload, seed) is not None:
            groups[question.question_type].append(Target(
                question.id, question.version, snapshot.input_hash, scope, question.question_type,
            ))
    ordered = [item for pair in zip_longest(*groups.values()) for item in pair if item is not None]
    return ordered[:limit]


async def lock_question(db: AsyncSession, target: Target) -> Question | None:
    question = await db.get(Question, target.question_id, with_for_update=True, populate_existing=True)
    if question is None or not candidate(question) or question.version != target.version:
        return None
    if (await resolve_course_scope(db, question.id) or DEFAULT_SCOPE) != target.scope:
        return None
    if await has_figure(db, question.id):
        return None
    return question


async def invoke_one(
    target: Target, client: LlmClient, seed: RubricSeed, *, rubric_id: UUID, timeout: int,
) -> tuple[str, int, int]:
    async with AsyncSessionLocal() as db:
        async with db.begin():
            question = await lock_question(db, target)
            if question is None:
                return "source_changed", 0, 0
            snapshot = await build_question_snapshot(db, question, course_scope=target.scope)
            messages = pilot_messages(snapshot.payload, seed)
            if snapshot.input_hash != target.input_hash or messages is None:
                return "source_changed", 0, 0
            run, reused = await create_run(
                db, question=question, question_version=target.version, course_scope=target.scope,
                idempotency_key=f"{PILOT}:{question.id}",
            )
            if reused:
                return "already_exists", 0, 0
            if run.input_hash != target.input_hash:
                raise RuntimeError("input_changed_before_reservation")
            model_snapshot = {
                "source": "configured_env_analyzer", "model_name": client.config.model,
                "prompt_version": PROMPT_VERSION, "rubric_version_key": seed.version_key,
            }
            run.config_snapshot = {
                **(run.config_snapshot or {}), "pilot": PILOT, "model": model_snapshot,
                "rubric": {"version_key": seed.version_key, "content_hash": seed.content_hash,
                           "calibration_status": seed.calibration_status},
                "prompt_version": PROMPT_VERSION,
            }
            await db.flush()
            claim = await claim_run(db, run_id=run.id, worker_id=PILOT, lease_seconds=3_600)
            if claim is None:
                raise RuntimeError("claim_denied_before_outbound")
            reservation = await reserve_call(
                db, run=run, kind="analyze", generation=claim.generation, lease_seconds=3_600,
            )
            if reservation is None:
                raise RuntimeError("budget_denied_before_outbound")
            run_id, reservation_id = run.id, reservation.id
        # Discard pre-call ORM versions: a concurrent editor can legitimately
        # advance Question.version during the external call.
        db.expunge_all()
        # Never expose queued to the reconciler: claim and reservation committed together.
        # Absolute timeout supplements HTTP read timeout; no repair, redirect or retry.
        completion: LlmCompletion | None = None
        result = "outbound_unknown"
        try:
            async with asyncio.timeout(timeout):
                completion = await client.complete_json(
                    messages, stage=PILOT, prompt_version=PROMPT_VERSION,
                    response_format={"type": "json_object"},
                )
            levels = validate_pilot_levels(completion.data, payload=snapshot.payload, seed=seed)
            result = "source_changed"
            async with db.begin():
                question = await lock_question(db, target)
                run = await db.get(QuestionMetadataRun, run_id, with_for_update=True, populate_existing=True)
                if (
                    question is None or run is None or run.status != "running"
                    or run.lease_owner != PILOT or run.generation != claim.generation
                    or datetime.now(timezone.utc) >= claim.deadline_at
                    or (await build_question_snapshot(db, question, course_scope=target.scope)).input_hash
                    != target.input_hash
                ):
                    raise ValueError("source_changed")
                saved = await save_model_assessment(
                    db, run=run, generation=claim.generation, difficulty_levels=levels,
                    rubric=seed, rubric_version_id=rubric_id, model_snapshot=model_snapshot,
                    evidence={"pilot": PILOT, "prompt_version": PROMPT_VERSION},
                )
                if not saved.adopted or saved.stale or saved.scope_superseded:
                    raise ValueError("source_changed")
                reservation = await db.get(MetadataCallReservation, reservation_id)
                if reservation is None:
                    raise RuntimeError("reservation_missing")
                settled = await settle_call(db, reservation, status="consumed", generation=claim.generation)
                if settled.status != "consumed" or not await finish_run(
                    db, run_id=run_id, generation=claim.generation, status="succeeded",
                ):
                    raise RuntimeError("claim_lost")
                score = saved.assessment.difficulty_final_score
                if score is None:
                    raise RuntimeError("missing_score")
                requested = "estimated_easy" if score <= 33 else "estimated_medium" if score <= 66 else "estimated_hard"
                basis, _ = await estimated_difficulty_basis(
                    db, question, requested=requested, rubric=await estimated_rubric(db),
                )
                if basis is None:
                    raise RuntimeError("estimate_unusable")
            result = requested
        except ValueError:
            if result == "outbound_unknown":
                result = "invalid_or_uncertain_response"
        finally:
            if not result.startswith("estimated_"):
                # On an ambiguous COMMIT, never retry the call. The state check below
                # leaves an already committed success intact.
                async with db.begin():
                    run = await db.get(QuestionMetadataRun, run_id, with_for_update=True, populate_existing=True)
                    reservation = await db.get(MetadataCallReservation, reservation_id)
                    if run is not None and run.status == "running" and run.generation == claim.generation:
                        if reservation is not None:
                            await settle_call(
                                db, reservation, status="consumed" if completion else "unknown",
                                generation=claim.generation,
                            )
                        await finish_run(
                            db, run_id=run_id, generation=claim.generation, status="failed",
                            error_code=result, stop_reason=result,
                        )
        return (result, completion.metrics.prompt_tokens or 0, completion.metrics.completion_tokens or 0) if completion else (result, 0, 0)


def main_runtime() -> Path:
    """Resolve the primary checkout even when the CLI is invoked from a linked worktree."""
    if settings.ENV != "development":
        raise RuntimeError("unexpected_deployment_environment")
    common = subprocess.run(
        ["git", "-C", str(Path(__file__).resolve().parents[2]), "rev-parse",
         "--path-format=absolute", "--git-common-dir"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    git_dir = Path(common).resolve(strict=True)
    root = git_dir.parent
    runtime = root / ".runtime"
    if git_dir.name != ".git" or Path.cwd() != root / "backend" or not runtime.is_dir() or runtime.is_symlink():
        raise RuntimeError("expected_main_backend_workdir")
    branch = subprocess.run(
        ["git", "-C", str(root), "symbolic-ref", "--quiet", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if branch != "refs/heads/main":
        raise RuntimeError("expected_main_backend_workdir")
    return runtime


async def main(args: argparse.Namespace) -> None:
    runtime = main_runtime() if args.apply else None
    url = async_engine.url
    if (
        url.get_backend_name() != "postgresql" or url.database != "questionbank"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or settings.METADATA_ANALYSIS_ENABLED
    ):
        raise RuntimeError("unexpected_database_or_global_analysis_enabled")
    config = resolve_model_config(ANALYZER)
    endpoint = urlsplit(config.api_url)
    if (
        not config.configured or not config.model or not endpoint.hostname
        or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
        or (endpoint.scheme != "https" and not (
            endpoint.scheme == "http" and endpoint.hostname in {"localhost", "127.0.0.1", "::1"}
        ))
    ):
        raise RuntimeError("configured_analyzer_unavailable")
    timeout = min(int(config.timeout), 150)
    if timeout < 1:
        raise RuntimeError("invalid_analyzer_timeout")
    client = LlmClient(ANALYZER, config=replace(config, max_attempts=1, timeout=timeout))
    seed = load_rubric_seed()
    async with AsyncSessionLocal() as db:
        async with db.begin():
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if await db.scalar(text("SELECT current_database()")) != "questionbank":
                raise RuntimeError("actual_database_mismatch")
            targets = await plan(db, seed, args.limit)
            fingerprint = canonical_hash({
                "pilot": PILOT, "rubric": seed.content_hash, "model": config.model,
                "endpoint_hash": hashlib.sha256(config.api_url.encode()).hexdigest(),
                "targets": [{**asdict(target), "question_id": str(target.question_id)} for target in targets],
            })
    print(json.dumps({
        "mode": "apply" if args.apply else "dry-run", "planned": len(targets), "plan_sha256": fingerprint,
        "by_type": dict(Counter(target.question_type for target in targets)), "max_calls": len(targets),
    }), flush=True)
    if not args.apply:
        return
    if args.apply != fingerprint or not targets:
        raise RuntimeError("plan_changed_or_empty")
    # A persistent exclusive intent bars repeated applies even if a source later
    # cascades its run away. The DB advisory lock is independent of the journal.
    if runtime is None:
        raise RuntimeError("expected_main_backend_workdir")
    async with async_engine.connect() as guard:
        if not await guard.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK}):
            raise RuntimeError("pilot_already_running")
        try:
            if await guard.scalar(select(exists().where(QuestionMetadataRun.idempotency_key.startswith(PILOT + ":")))):
                raise RuntimeError("pilot_already_recorded")
            fd = os.open(runtime / f"{PILOT}.intent", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w") as intent:
                intent.write(f"{fingerprint} {len(targets)}\n")
                intent.flush()
                os.fsync(intent.fileno())
            await guard.commit()
            async with AsyncSessionLocal() as db, db.begin():
                published = await db.run_sync(lambda session: publish_rubric_seed(
                    session, version_key=seed.version_key, seed=seed,
                ))
            tallies: Counter[str] = Counter()
            input_tokens = output_tokens = 0
            settings.METADATA_ANALYSIS_ENABLED = True  # Only this CLI process, not app/worker configuration.
            try:
                for target in targets:
                    outcome, prompt_tokens, completion_tokens = await invoke_one(
                        target, client, seed, rubric_id=published.id, timeout=timeout,
                    )
                    tallies[f"{target.question_type}:{outcome}"] += 1
                    input_tokens += prompt_tokens
                    output_tokens += completion_tokens
                    print(json.dumps({"processed": sum(tallies.values()), "outcomes": dict(tallies),
                                      "reported_input_tokens": input_tokens,
                                      "reported_output_tokens": output_tokens}), flush=True)
            finally:
                settings.METADATA_ANALYSIS_ENABLED = False
        finally:
            await guard.rollback()
            await guard.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
            await guard.commit()


async def entry(args: argparse.Namespace) -> None:
    try:
        await main(args)
    finally:
        await async_engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, choices=range(2, MAX_QUESTIONS + 1), default=8)
    parser.add_argument("--apply", metavar="PLAN_SHA256", help="Apply exactly the verified read-only plan, once")
    ns = parser.parse_args()
    try:
        asyncio.run(entry(ns))
    except Exception as exc:
        # Provider/driver exceptions may contain response bodies, URLs or SQL values.
        public_codes = {
            "actual_database_mismatch", "budget_denied_before_outbound", "claim_denied_before_outbound",
            "claim_lost", "configured_analyzer_unavailable", "estimate_unusable", "expected_main_backend_workdir",
            "input_changed_before_reservation", "invalid_analyzer_timeout", "missing_score", "pilot_already_recorded",
            "pilot_already_running", "plan_changed_or_empty", "reservation_missing",
            "unexpected_database_or_global_analysis_enabled", "unexpected_deployment_environment",
        }
        code = str(exc) if type(exc) is RuntimeError and str(exc) in public_codes else "execution_failed"
        parser.exit(1, f"Pilot stopped: {code}\n")
