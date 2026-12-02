# Key Profiles Pre-Push Verification

**Verdict: FAIL**

Two tiny offline Node probes: **1 passed, 1 failed**. Source remained read-only; only this report was added. No browser, live API, hardware, subagents, or full suite.

## Regression

**P1 — Malformed imported key codes persist and break profile rendering.** `app/web/controls.js:62` validates `code` through a coercing regular expression without requiring a string. This JSON is accepted:

```json
{"name":"Array code","bindings":{"drive_forward":[{"code":["KeyI"],"ctrl":false,"alt":false,"shift":false,"meta":false}]}}
```

The actual `createBrowser().importProfile()` path, exercised with inert event-registration stubs, persisted and activated `Array code`. Calling `label("drive_forward")` then threw `value.code.replace is not a function` (`:107`). The same formatter is used by editor rendering (`:367–369`) and main-page labels (`app/web/app.js:123`). Stored-profile reload uses the same permissive validator (`controls.js:244`), so reloading does not repair it. Require `typeof value.code === "string"` before regex validation; reject before persistence.

## Passing Coverage

The other probe verified named save/reload, JSON export/import, duplicate-name rejection, per-action/all resets, reset conflict atomicity, duplicate aliases, modifier-chord conflicts, corrupt JSON/collection fallback, denied storage reads, unavailable storage, and quota-failed save/select/reset/delete preserving active state. All **48 actions** have labels/groups and hold or discrete dispatch coverage. Static review confirms label-refresh callbacks and the file-import size guard (`controls.js:298,412`). Native file selection/download and rendered accessibility were not exercised.

## Resolution

**Verdict: PASS.** Primitive-string checks and strict nested arrays reject malformed imports/storage atomically. Chorded-mouse releases suppress only their pointer until fresh press; touch/alias owners survive. Unbound `logs` action added. `node --test tests/test_controls.cjs`: **59 passed**, preserving all 54 prior cases plus five regressions.
