# Startup Removal / Automatic Selection

**Verdict: FAIL**

Tiny offline Python probes exercised inference, suppression, and full empty-route exports using event-only PID functions; production files remained untouched.

## Release Regressions

1. **Earlier mission calls disappear from automatic selection after alias rebinding.** `app/pid_inference.py:165–179,585–641` uses the final alias map for every startup statement. With `run5()` calling the mapped drive function and `setup()` recording initialization, append:
   ```python
   setup()
   go = run5
   go()
   go = setup
   go(); KEEP = 42
   ```
   Inference returns `ready=True`, no issues, and `startup_calls=[]`. Full export executes `['ready', 'motion', 'ready']`, with no suppression report. Expected: `['ready', 'ready']`; explicit `['run5']` achieves this. Track aliases at each call site or reject ambiguity.

2. **Loop-created aliases bypass explicitly selected mission suppression.** `app/code_generator.py:238–260` only recognizes currently active callees and discards loop bindings without detecting newly created aliases:
   ```python
   setup()
   for _ in [0]:
       go = run5
   go(); KEEP = 42
   ```
   Full export with explicit `startup_calls=['run5']` succeeds, reports no removals, and executes `['ready', 'motion']`. Automatic inference also incorrectly returns ready with an empty selection. Expected: suppress motion or explicitly reject unsupported loop dispatch.

## Passing Controls

Direct calls, result assignments, main guards, runner wrappers, ordinary alias rebinding, initialization, and adjacent `KEEP=42` survive correctly. Mixed expressions, direct loop calls, and conditional alias ambiguity explicitly reject; these are supported limitations. No full suite, hardware, live server, or subagents were used.
