# Implementation Plan: 组卷网refresh草稿自动匹配既有正式题

## Purpose

This file is the execution index. Keep step-level implementation details in `implement/` shards.

## Execution Waves

1. TBD

## Dependencies

- TBD

## Validation Gates

- Backend changes: `ruff check app/` -> `python -m pytest tests/`
- Database / migration changes: also run `alembic upgrade head`
- Frontend changes: `npm run lint` -> `npm test` -> `npm run build`

## Rollback Plan

- Detailed rollout / rollback notes live in `implement/99-rollout.md`.

## Shard Index

- `implement/01-backend.md` — backend changes, tests, validation
- `implement/02-frontend.md` — frontend changes, tests, validation
- `implement/03-migration.md` — migrations, compatibility, data repair
- `implement/04-tests.md` — test matrix and manual verification
- `implement/99-rollout.md` — rollout, rollback, operational notes
