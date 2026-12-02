# Inversion Pre-Push Verification

**Verdict: PASS — offline export contract.**

Two focused regressions passed (`2 passed in 0.02s`):

```sh
.venv/bin/python -m pytest -q -p no:cacheprovider \
  tests/test_pid_profiles.py::test_motor_inversion_adapts_drive_attachment_and_encoder_frames \
  tests/test_pid_profiles.py::test_startup_absolute_positions_before_zeroing_and_ignores_relative_inversion
```

- **Paired/individual output and relative frame:** Remapped F/E drive ports become E/F; left inversion produces tank commands `(-25, 25)`. Logical reset `+5` becomes raw `-5`, individual run `+25` becomes `-25`, and relative readback remains logical `+5`. Inverted attachment target `+90` becomes raw `-90`; positioning speed remains `30`. The underlying motor module retains raw encoder values. Evidence: `tests/test_pid_profiles.py:335–363`; adapter implementation `app/code_generator.py:349–370`.
- **Absolute startup physical frame:** With attachment inversion enabled, initial absolute angle `10°` approaches target `30°` using positive raw commands, reaches `28°` within the stated `2°` tolerance, stops, and resets the relative encoder afterward. Evidence: `tests/test_pid_profiles.py:438–449`; raw startup imports/control loop `app/code_generator.py:447–468,613–617`; generated-reference exemption `:397–398,820–821`.

Execution used controlled fake firmware modules, not physical motors or a mounting/trajectory simulation. Hardware behavior remains unverified. No source edits, full suite, live service, restarts, or hardware access were performed.
