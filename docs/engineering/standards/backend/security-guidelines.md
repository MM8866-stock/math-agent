# Security Guidelines

> Security review checklist for backend development. The Superpowers design,
> implementation, and code-review stages MUST run through this checklist whenever a change touches authentication,
> authorization, file upload, SQL, or sensitive-data handling.
>
> Background: this checklist replaces the retired standalone `security-reviewer`
> sub-agent. Security review is part of the normal Superpowers design, plan,
> implementation review, and completion verification flow. See
> `docs/decisions/0007-迁移到-superpowers-开发主线.md`.

---

## When This Applies (Trigger)

Run this checklist during design review, code review, and completion verification when the diff touches any of:

- Authentication / JWT handling
- Authorization / multi-tenant `tenant_id` scoping
- File upload / storage paths
- SQL queries (raw SQL, `text()`, string interpolation)
- Logging or error responses that could leak secrets
- New third-party dependencies

If none of these are touched, note "no security-sensitive surface" and move on.
Do not pad the report.

---

## Review Surface (project-specific)

### 1. File Upload

Files: `backend/app/api/files.py`, `backend/app/utils/security.py`,
`backend/app/utils/storage.py`.

- MIME / magic-bytes validation cannot be bypassed; declared extension is checked
  against the real content type.
- Filename is sanitized for path traversal (`sanitize_filename`); the on-disk path
  cannot be constructed to escape the storage directory.
- Size limit is enforced BEFORE the file is written to disk, not after.

### 2. Authentication / JWT

Files: `backend/app/utils/security.py` (`create_jwt_token` / `decode_jwt_token`).

- `JWT_SECRET` is not hardcoded and has no weak default.
- Algorithm cannot be downgraded (reject `alg=none`).
- Expiry and signature verification are complete and not skippable.

### 3. Multi-tenant Authorization

- Every query is scoped by `tenant_id`.
- No cross-tenant read/write; no IDOR (object id from the request is always
  re-checked against the caller's tenant).

### 4. SQL Injection

- No string-concatenated SQL.
- ORM binding or parameterized queries only; `text()` never interpolates raw user
  input.

### 5. Sensitive-data Leakage

- Logs, error responses, and `llm_call_log` never write out secrets, tokens, or
  user PII.
- `.env` values are not read into any outbound-capable path.

### 6. Dependencies

- New dependencies are trusted, version-pinned, and not typosquatting variants.

---

## Report Format (inside the check report)

For each finding, cite `file:line` + a one-line severity call + the concrete
exploit scenario + a fix direction. If nothing is found on a triggered surface,
say so explicitly. Do not invent findings to look thorough.

---

## Fix Ownership

The implementation or review agent fixes findings that are safe and within scope.
Findings that require a product or architecture decision must be escalated to the
user instead of being silently resolved.
