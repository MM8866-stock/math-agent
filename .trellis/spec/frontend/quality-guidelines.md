# Quality Guidelines

> Code quality standards for frontend development.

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

### React Effect State Updates

React lint in this project enforces `react-hooks/set-state-in-effect`. Do not call
state setters synchronously in an effect body just to derive or reset local UI
state from props/state. Put reset logic in the user event or async loader that
causes the transition, and let effects update state only from asynchronous
callbacks or subscriptions.

Wrong:

```tsx
useEffect(() => {
  setLoading(true)
  setError(null)
  void loadData(id).then(setData)
}, [id])
```

Correct:

```tsx
function handleSelect(id: string) {
  setData(null)
  setError(null)
  void selectItem(id)
}

useEffect(() => {
  let canceled = false
  void loadData(id)
    .then((data) => {
      if (!canceled) setData(data)
    })
    .catch((error) => {
      if (!canceled) setError(error.message)
    })
  return () => {
    canceled = true
  }
}, [id])
```

---

## Testing Requirements

<!-- What level of testing is expected -->

(To be filled by the team)

---

## Code Review Checklist

<!-- What reviewers should check -->

(To be filled by the team)
