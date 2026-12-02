# Desktop Layout / Accessibility

**Verdict: FAIL**

Static review of `index.html`, `style.css`, `setup.css`, and `controls.css`, with targeted JavaScript checks for generated semantics. No browser, application API, hardware, or production edits. Existing screenshots are historical rendered evidence, not fresh verification of this working tree.

## Significant Regressions

1. **P2 — Log disappears below the field’s initial viewport.** `app/web/index.html:138-139` inserts diagnostics before the log; `app/web/style.css:60,64-65,138` confines everything to a scrolling field row. Both `verification/desktop-1280.png` (1280×800) and `desktop-overview.png` (1440×1080) show no visible log. Errors require discovering and scrolling the nested field panel. Reserve a visible log row and constrain/scroll diagnostics independently. Recheck both desktop sizes with populated diagnostics and error messages.

2. **P2 — Persistent STOP overlaps route actions.** `app/web/controls.css:39` fixes STOP over the bottom-right content without reserving space; `app/web/app.js:155-160` installs it on the page. Both desktop screenshots show it covering the Clear button (`app/web/index.html:157`) and part of the insertion row. Pointer clicks in the overlap invoke emergency stop instead of the intended route action. Reserve a dedicated stop area or offset the route footer; retain persistent visibility.

## Accessibility Checks / Limits

Static evidence confirms named Setup/Controls dialogs, labeled generated controls, visible focus rules, bounded dialog scrolling, and global reduced-motion suppression (`style.css:203-207`). Screenshots cannot prove keyboard traversal, focus restoration, screen-reader announcements, or reduced-motion behavior; these remain unrendered checks.
