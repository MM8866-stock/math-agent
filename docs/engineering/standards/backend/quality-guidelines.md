# Quality Guidelines

> Code quality standards for backend development.

---

## Overview

<!--
Document your project's quality standards here.

Questions to answer:
- What patterns are forbidden?
- What linting rules do you enforce?
- What are your testing requirements?
- What code review standards apply?
-->

(To be filled by the team)

---

## Forbidden Patterns

<!-- Patterns that should never be used and why -->

(To be filled by the team)

---

## Required Patterns

<!-- Patterns that must always be used -->

### Scenario: Secret and Env Overrides Must Preserve Explicit Empty Values

#### 1. Scope / Trigger

- Trigger: backend code that accepts secret, token, API key, endpoint, or env-backed
  configuration overrides for an external integration.
- Applies to direct client constructors such as `MinerUClient(token=...)`, test
  doubles, and any service boundary that can otherwise fall back to `settings`.

#### 2. Signatures

- Constructor override pattern:
  ```python
  def __init__(self, token: str | None = None):
      self.token = settings.SERVICE_TOKEN if token is None else token
  ```

#### 3. Contracts

- `None` means "no override was provided; read the configured environment value".
- `""` means "an explicit empty credential was provided; treat it as missing".
- Empty or whitespace-only credentials must fail before HTTP requests, queue
  dispatch, or paid external calls.

#### 4. Validation & Error Matrix

| Condition | Required behavior |
|---|---|
| `token is None` and `settings.SERVICE_TOKEN` is set | Use the configured token |
| `token is None` and `settings.SERVICE_TOKEN` is empty | Raise the integration's configured-token error before HTTP |
| `token == ""` or whitespace | Raise the configured-token error before HTTP; do not fall back to settings |
| `token` is non-empty | Use the explicit token |

#### 5. Good/Base/Bad Cases

- Good: production code constructs `MinerUClient()` and uses `MINERU_TOKEN` from
  `backend/.env`.
- Base: tests construct `MinerUClient(token="fake-token")` and assert request
  headers or mocked behavior.
- Bad: tests construct `MinerUClient(token="")` and accidentally use the real
  `.env` token because the constructor used `token or settings.MINERU_TOKEN`.

#### 6. Tests Required

- Unit tests for external clients must cover explicit empty credentials.
- Assertion point: no HTTP request is made and the client raises the expected
  business error before any paid or external side effect.

#### 7. Wrong vs Correct

Wrong:

```python
self.token = token or settings.MINERU_TOKEN
```

Correct:

```python
self.token = settings.MINERU_TOKEN if token is None else token
```

---

## Testing Requirements

<!-- What level of testing is expected -->

- Tests that compare ORM rows created in the same flush must not rely on
  `created_at` alone for deterministic ordering. PostgreSQL may assign the same
  timestamp to multiple rows in one flush, so assertions should either add a
  stable tie-breaker such as primary key / source order, or compare rows by the
  business identifier being verified.

---

## Code Review Checklist

<!-- What reviewers should check -->

(To be filled by the team)
