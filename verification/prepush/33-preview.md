# Preview Worker Pre-Push Verification

**Verdict: PASS**

Read-only source review plus tiny offline worker probes on macOS / Python 3.14.6. No confirmed regressions.

## Evidence

- `app/preview_worker.py:119–159`: 1 MiB UTF-8 source limit, 2 MiB serialized request/response limits, and parent-side `asyncio.wait_for` around launch, execution, and exchange. Oversized stdout is rejected during incremental reading.
- `app/preview_worker.py:76–99,160–169`: cleanup kills the worker, closes stdin, drains/reaps with a one-second budget, and shields cleanup from cancellation. Cancellation propagates afterward.
- `app/preview_worker.py:42–73`: validates result shape, finite numeric duration/coordinates, ordered trace, and bounded console; returns only recognized fields. Serialization prohibits NaN.
- `app/spike_sim_runtime.py:174–181,410–412`: trace compaction caps retained points at 4,096; console retains 50 lines of at most 2,048 characters.

Ten selected cases from `tests/test_simulator_regressions.py` passed in **0.65 s**: busy-loop/print-loop deadlines, cancellation/reaping, oversized worker output/reaping, oversized source, malformed results, and trace/console bounds. Invocation used `python -B -m pytest -q -p no:cacheprovider` with explicit test selectors.

Additional tiny probes rejected NaN duration, infinite pose, and excessive trace length. A worker writing nested extraneous JSON to stdout returned a bounded error and was reaped (exit 0).

## Scope

Windows launch behavior was inspected, not executed. Process isolation is intentionally not an OS sandbox. No full suite, hardware, live port 8765, or subagents used; production source unchanged.
