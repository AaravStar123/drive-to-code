# Automatic Setup UI Pre-Push

**Verdict: PASS** — both isolated Node regressions passed; no regression found in the reviewed flow.

## Verification

Executed the actual `app/web/setup.js` in a Node VM with DOM/API stubs, deferred responses, and a deterministic clock. Added closure access only to the in-memory copy. Application source remained unchanged.

1. **Default flow, debounce, rapid pastes:** opening exposes exactly “Your PID” and “Your motors”; Advanced-only controls remain hidden. Input disables Continue/Save immediately. Repeated edits restart the 300 ms debounce. Older successful responses and rejected requests cannot replace the latest source, mappings, readiness, or pending state. Motor-port swaps survive inference. Continue reaches the motor/save step.
2. **Lifecycle and save admission:** failed-load Retry survives the previous dialog’s queued close event. Discard/reopen ignores old opening/paste responses and restores saved settings. Failed forced inference prevents persistence. Concurrent Save is rejected while busy. The automatic save payload retains source, selected ports, inversion, and startup settings. A mocked disconnect-required rejection preserves the dirty draft and permits retry; successful retry closes and invalidates the session.

Static confirmation: `app/ui.py:254–298` rejects setup writes while robot/recording/busy, re-infers automatic values, validates the candidate, and checks code generation before persistence.

Reproduce:

```sh
node /private/var/folders/cc/n2mhvtmx0gqd73tgdpv1gnkc0000gp/T/opencode/prepush42-auto-ui.cjs
```

Limits: DOM/native-dialog behavior and backend persistence were stubbed; server admission was inspected statically. No browser, live port 8765, hardware, subagents, or full-suite execution.
