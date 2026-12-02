# Route Geometry Pre-Push

**Verdict: PASS**

Two isolated offline regressions passed: **2 passed in 0.15s**.

Evidence: `verification/prepush/18_route_geometry_test.py`.

1. **Edited headings, planned endpoints, inserted movements:** Editing a recorded pivot from 90° to 45° preserves its measured 89.8° end heading. Route summary, insertion boundaries, and JSON round-trip use 45°, ignoring trailing attachment telemetry. Geometry-changing edits invalidate the endpoint; undo restores `[12, 34]`, and redo invalidates it again. Controller insertion checks cover forward/reverse drives, both pivots, attachments, and all four arc types. Inserted commands inherit the planned heading and have invalid measured geometry.
2. **Arc conversion:** Heading, left/right distance, and type edits reject conversion. Upstream edits, inserted predecessors, and zero-length chords also reject it. Each rejection preserves route JSON, revision, undo, and redo stacks. Forward and reverse measured arcs convert to three movements with the expected 28.3-cm chord, planned 90° final heading rather than measured 89.8°, retained edited speed of 35%, and correct endpoint. Undo restores the annotated original.

Reviewed `app/route_model.py:353-406,453-504,525-540` and `app/controller.py:752-767`.

Command: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider verification/prepush/18_route_geometry_test.py` (temporary settings isolated under the approved OpenCode temporary directory).

Production files remained read-only. No full suite, hardware, live port 8765, or child agents were used.
