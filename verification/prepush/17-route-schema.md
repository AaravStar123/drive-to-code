# Route Schema Pre-Push

**Verdict: FAIL**

Offline verification: 53 focused pytest cases passed (27 deselected), covering route-model and recording-regression import/schema/finite/atomic/edit behavior. Additional probes rejected 114 malformed scalar, encoder-field, and coordinate values; four failed controller imports preserved route/recorder identity, revision, undo, and redo. Recovery accepts exactly 5 MiB and rejects 5 MiB + 1 byte. Production code unchanged; probes used temporary configurations, without servers or hardware.

## 1. Failed Finite Edit Commits And Poisons Recovery — P2

`app/controller.py:750–751,1048–1050`; `app/code_generator.py:683`.

Reproduce: create a controller with temporary settings and one 10 cm forward movement, then call `route_op('update', index=0, changes={'distance_cm': 1e308})`.

Observed: `OverflowError: cannot convert float infinity to integer`, but distance becomes `1e308`; revision advances 3→4, undo grows 1→2, and redo is erased 1→0. Autosave already contains the rejected edit. A fresh controller rejects recovery and starts with zero movements. Validate generated-code arithmetic before committing edits or autosaving.

## 2. Accepted Import Exceeds Its Own Recovery Limit — P2

`app/route_model.py:556–583`; `app/route_store.py:20–21,27–39`.

Reproduce: import an empty valid route with `meta={'blob': 'é' * 900000}`. Its UTF-8 API request body is **1,800,139 bytes**, below the 5 MiB request limit. Import succeeds without save errors; ASCII-escaped autosave grows to **5,400,139 bytes**. Restart reports `Route recovery file exceeds 5 MiB` and opens `Untitled route`. Apply a consistent serialized-byte budget before accepting/replacing/saving a route.

## Resolution

UTF-8 serialization, compact fallback, and atomic 5 MiB candidate checks fix finding 2. Finding 1 awaits controller pre-commit code-generation validation. Focused checks: 88 passed; two controller-integration tests fail.
