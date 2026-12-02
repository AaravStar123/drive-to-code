# Callable Mapping And Runloop Dependencies

**Verdict: PASS** — scoped offline verification.

Reviewed `app/pid_profile.py:223–241` (parameter/default metadata), `153–187` (surviving import bindings), and `app/code_generator.py:508–560,595–602,754–779,839–845` (mapping, async dependency generation, execution).

Added two regressions in `verification/prepush/test_09_callables.py`:

1. Execute an async positional-only/keyword-only drive with reordered tokens and reverse speed. Exact results: `(-20,10,30,600,(1,2))` with heading mapped; `(-20,10,91,600,(1,2))` with trailing defaults omitted. Static metadata correctly identifies async status, declaration order, and required/default parameters.
2. Execute both generated fragments and full exports for five runloop cases: absent import, existing alias, rebound import, generated-name collision, and imported `run` function. Every case records `[('drive',4,20,0),('turn',90,'right',25)]`, one 13-ms settle per invocation, and exactly one full-export launch. Rebound/colliding values survive.

Existing focused checks cover missing required arguments, unsupported callable rejection, optional-parameter gaps, and async startup yielding/timeout cleanup.

Exact command, from repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. .venv/bin/python -m pytest -q -p no:cacheprovider verification/prepush/test_09_callables.py tests/test_pid_profiles.py::test_unsatisfied_required_parameters_rejected tests/test_pid_profiles.py::test_unsupported_call_contracts_rejected tests/test_pid_compat_regressions.py::test_argument_defaults_preserved_and_unrepresentable_gap_is_explicit tests/test_pid_compat_regressions.py::test_async_startup_yields_and_rebound_runloop_is_not_reused
```

**Evidence:** `11 passed in 0.04s`. No production edits; execution used synthetic PID bodies and stub firmware modules. Hardware behavior remains outside this check.
