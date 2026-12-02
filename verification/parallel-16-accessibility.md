# Static Accessibility / Desktop Review

Scope: `app/web/setup.js`, `setup.css`, and `index.html`; single captured source snapshot during concurrent editing. No browser, API, or production changes. Findings below concern static markup; runtime accessibility-tree changes were not verified. Setup JavaScript coverage was limited by truncated tool output.

## Findings

1. **Medium — Route controls lack explicit accessible labels.** `app/web/index.html:145`, `:150`: `#routeName` and `#insertKind` have neither associated labels nor ARIA names. Their current value/selected option does not communicate their purpose reliably when tabbing with a screen reader. Add visible labels associated by `for`, or `aria-label="Route name"` and `aria-label="Movement to insert"`. Verify that each announces its purpose and current value separately.

2. **Medium — Reorder buttons expose symbols rather than action names.** `app/web/index.html:181-182`: `#edUp` and `#edDown` contain only ▲ and ▼, with no accessible action label. Keyboard users can reach them, but screen-reader users receive an ambiguous symbol instead of the movement-reordering action. Add `aria-label="Move movement up"` / `"Move movement down"`; a `title` can additionally help desktop pointer users.

3. **Medium — Existing dialogs lack explicit names.** `app/web/index.html:216-217`, `:238-239`, `:251-252`: Connect, Settings, and Run confirmation use native `<dialog>` elements, but their headings are not associated through `aria-labelledby`, and the dialogs lack `aria-label`. Give each heading a unique ID and reference it from its dialog so entering a modal announces its purpose.

## Checked / Limits

`setup.css:24` enforces `[hidden] { display: none !important; }`, preventing competing layout rules from exposing hidden setup panels. `:26-27` supplies visible focus outlines; `:294-301` handles reduced motion and forced colors. The captured `setup.js:1224` hides prior panels before opening; `:1245` attempts initial field focus after loading. Normal-flow simplification toward PID + motors should preserve these behaviors. Full tab order, automatic-step focus transitions, and runtime labels remain unverified in this static pass.
