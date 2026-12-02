# Odometry Pre-Push

**Verdict: FAIL**

Read-only source review; deterministic in-memory/virtual-time probes only. No full suite, hardware, live service, or subagents.

## Verified

Four targeted existing tests passed: heading wrap, getYaw sign, signed reversal/coast, and learned virtual reversal. A separate counter-reset probe confirmed `reset_tracking()` discards encoder/yaw baselines without changing position/distance or mounting signs; a 30° reference plus fresh 10° yaw yields 40°.

## New Regressions

1. **Configured inversion corrupts simulator position.** `app/controller.py:166–177` supplies raw simulator mounting signs, but `hub/receiver.py:153–158` already multiplies encoder telemetry by configured inversion. Reproduce using defaults, zero field origin, `right_inverted=True`, `right_encoder_sign=-1`; VirtualHub config at .02s, forward 200/200 DPS from .1–.6s, finish .9s. Feed telemetry through controller-created/reset sim odometry. Physical forward displacement: **3.984032 cm**; odometry: **0 cm**. Default non-inverted control: 3.957784 cm. Effective odometry signs must account for both mounting and receiver normalization.

2. **First-interval reversal permanently poisons mounting learning.** `app/recorder.py:85–89` learns from the latest command despite residual travel. With `Odometry(10)`, baseline positions `(0,0)` and commands `(100,100)`, then positions `(-10,10)` with commands `(-100,-100)`, forward coast incorrectly learns `[1,-1]`: **y=-1 cm instead of +1**. Subsequent genuine reverse travel remains inverted. A virtual receiver probe also reproduced this. Defer learning across ambiguous command transitions; retain established signs for signed travel.
