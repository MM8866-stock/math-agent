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

(To be filled by the team)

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
