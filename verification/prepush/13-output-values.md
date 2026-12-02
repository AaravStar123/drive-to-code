# Output Values

**Verdict: FAIL**

## Must-Fix Regressions

1. **P2 — Arc export rejects valid high-precision gains.** `app/code_generator.py:729–737` formats PID gains through movement-only `fmt()` (`60–65`). An offline probe applied `KI_DRIVE=1.23456789e-10` through `Settings.validated_update`; `patch_constants()` preserved it exactly, but exporting a normal 10/4 cm arc raised `Movement value is below the supported output precision`. Larger gains also lose digits beyond six decimals. Use full-precision numeric serialization for generated tuning constants, matching `patch_constants()`.

2. **P2 — Attachment deadlines silently fail to extend for constant/expression defaults.** `app/pid_profile.py:223–237` represents nonliteral defaults as strings; `app/code_generator.py:551–556` extends only numeric defaults. With `att_max_deg=500`, speed 40%, targets 2000 then −2000 degrees, and initial duration 10 seconds, `timeout=3000` correctly received 22000/42000 ms. Equivalent `timeout=3 * 1000` and `timeout=DEFAULT_TIMEOUT` (`DEFAULT_TIMEOUT=3000`) both retained 3000/3000 ms. These accepted contracts can abort long movements prematurely. Safely resolve bounded numeric defaults or require explicit timeout mapping when extension cannot be established.

## Verification

One tiny offline `python -B` assertion probe; synthetic call recording and AST inspection only. Passed cm/degrees/rotations conversion, reverse sign, dps scaling, small nonzero output, zero/sub-resolution speed rejection, formatting-underflow rejection, and atomic rejection of four invalid imported physical limits. Literal attachment timeout propagation also passed.

No full suite, hardware, live service, or subagents used. Application source remained unchanged.
