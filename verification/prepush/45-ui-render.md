# UI Rendering Pre-Push Verification

**Verdict: PASS — scoped offline verification.**

Two focused Node VM regressions passed: **2 passed, 0 failed** (71.8 ms).

1. **Imported values and escaping:** Harmless `<ui-marker data-note="quoted">A & B's</ui-marker>` values remained in route-name/editor input properties, timeline/summary text, encoder/notes text, settings input values, and mismatch text. Warning, code-highlight, and PID-path HTML escaped marker markup. `esc()` encoded all five HTML-sensitive characters.
2. **Canvas/rAF survival:** Invalid coordinates were skipped; repeated drawing exceptions retained exactly one queued animation callback and suppressed duplicate logs. Successful recovery cleared the error flag. Robot-drawing exceptions balanced save/restore. Context loss/restoration, unavailable context, invalid preview traces, and subsequent valid previews preserved scheduling.

**Source evidence:** `app/web/app.js:267–350,399–411,581–613` uses text/value properties or escaped HTML. Settings legends and dataset keys originate from the fixed layout, not imported strings. `setup.js:72–128,949–957,1528–1557` uses text/value/attribute setters for imported profile presentation; attribute values are not interpolated into HTML. `app.js:650–741` requeues in `finally`, validates route/robot geometry, and restores drawing state in `finally`.

**Reproduce:**

```sh
node --test /private/var/folders/cc/n2mhvtmx0gqd73tgdpv1gnkc0000gp/T/opencode/45-ui-render.cjs
```

The temporary harness extracts actual application functions and reuses inert existing test helpers. Its initial function-extraction error was corrected before the passing run. DOM parsing and native graphics-driver behavior remain unverified. Application source was read-only; no live API, browser, hardware, subagents, or full suite was used.
