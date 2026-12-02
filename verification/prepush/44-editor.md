# Editor Pre-Push Verification

**Verdict: FAIL**

Two focused Node/VM regressions executed actual `app.js` functions with inert DOM, deferred API promises, captured commands, and clipboard stubs. Both exposed failures. Source remained unchanged; no browser, live API, hardware, subagents, or full suite was used.

1. **P1 — Move followed by Apply edits the wrong movement.** With `[A, B]`, select A, change its notes, click Down, then Apply before the route broadcast. Observed commands: `move(index=0,to=1)` followed by `update(index=0)`. Applying the controller's ordered index semantics changes B, not A. `app/web/app.js:367–395` retains the old selection until a broadcast and transmits no identity; `app/controller.py:744–751` resolves only indices. Bind mutations to stable IDs/revisions, or block further edits until the reorder acknowledgment.

2. **P2 — HTTP-first route replacement unlocks stale editor/code.** Cache a full program, open another route, resolve HTTP before its WS snapshot. Observed: `routeLoading=false`, old movement A selectable, Apply enabled, Copy enabled; clipboard receives the previous route's program. `app/web/app.js:463–476` releases the guard at HTTP completion without replacing the route or invalidating the cache; `:424–445` therefore permits stale copying. Invalidate on replacement start and retain the guard until the matching route snapshot arrives. Separate server outboxes (`app/ui.py:67–81,98–102,338–345`) permit this ordering.

Passing assertions: dirty drafts survive broadcasts, reordering, and reselection; selected deletion removes its draft and hides the editor; stale generation responses and late errors cannot overwrite current code; pending full-program copying is blocked; WS-before-HTTP replacement clears selection.
