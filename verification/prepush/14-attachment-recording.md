# Attachment Recording

**Verdict: PASS — deterministic recorder scope.**

No regressions found. Production files were read-only.

## Evidence

- Ten selected cases from `tests/test_recording_regressions.py` passed in **0.38s**: reversal with signed/legacy commands and merging enabled/disabled; settled reversal/speed boundaries; same-direction merge metadata/duration; drive-before-attachment commitment; missing/tiny segment queue advancement; captured port; duplicate-sample settling.
- Two additional inline, in-memory sample probes passed **22 cases**, using copied default settings:
  1. **16 boundary combinations:** merge on/off × continuous/released input × forward/reverse × 40/80% speed. Encoder positions progressed `0 → 100 → 120`, then `220` or `20`. Exact transition/stop snapshots preserved the 120° boundary when splitting, retained both reversal targets, preserved speed changes, and merged only compatible movement. Total duration remained 0.20s; queues drained without uncertainty notes.
  2. **Six command-order permutations:** drive/C/D started in every ordering; D settled first, C second, and drive was flushed last. Only the completed command-order prefix committed early; final route matched start order in all six cases, with no pending entries.

Implementation evidence: `app/recorder.py:202–215` orders commits, `218–280` splits attachment segments and captures metadata, and `401–427` checks merge compatibility and retains accumulated metadata.

## Boundary Limit

These results establish recorder behavior with supplied samples. `app/controller.py:489–493` still invokes recording without measured command-boundary snapshots; preceding-telemetry uncertainty remains explicitly reported by `app/recorder.py:182–200`. Exact between-report excursion capture is therefore not established for that path.

No full suite, hardware, live service, or additional agents were used.
