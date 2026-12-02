# Input Lifecycle Pre-Push Verification

**Verdict: FAIL**

## Finding

**P1 — Chorded mouse input can keep driving after the initiating button is released.** `app/web/controls.js:435–447` accepts primary-button `pointerdown` but handles release only through `pointerup`, cancellation, or capture loss. Mouse sequence: hold left on Forward → press right while retaining left → release left while retaining right. Pointer Events delivers the intermediate button changes as `pointermove`, not `pointerup`; the pad never examines `buttons`. A Node replay through the actual registered listeners leaves `drive_forward` active with `buttons=2`. `app/web/app.js:92` continues refreshing that motion every 100 ms until the remaining button is released. Cancel this pointer's contribution when its initiating button disappears from the button mask, preserving other owners and requiring a fresh press before rearming.

## Verification

- Twenty targeted existing Node regressions passed: independent keyboard/pointer ownership, editable/native focus, blocked input, lifecycle suppression, reconnect, E-stop, and physical release/repress.
- Additional inert listener checks passed for capture loss, pointer cancellation, capture exceptions, and modal-open mutation handling; independent owners remain intact.
- Actual `connectWs`, `onMessage`, `renderStatus`, `estop`, and `clearEstop` executed with inert WebSocket/DOM stubs. Reconnect and E-stop rearm suppressed held keys, including keys first pressed while disabled, until release/repress.

Source remained read-only. No live API, browser, hardware, subagents, or full-suite execution. Native browser event delivery remains unverified; the finding replays standard chorded-mouse event semantics.
