# Generated Arcs

**Verdict: PASS**

**Actionable regressions:** None reproduced.

## Verification

- Seven focused pytest cases passed: `test_arcs_use_gyroArc_with_both_wheel_distances`, `test_arc_fragment_contains_helper_and_preserves_full_circle`, `test_custom_arcs_without_heading_pid_are_explicitly_unsupported`, and four `test_blocks_arc_gain_and_corrected_motor_cap` variants. Cache disabled; 20-second subprocess deadline.
- Eighteen additional offline probes used fresh settings and `SpikeRuntime.run_source`, bypassing preview-level automatic motor cleanup. Each simulation had a 12-second virtual ceiling; probe batches had 15/20-second wall deadlines.
- Built-in and Blocks exports replayed signed 270°/360° sweeps, both directions, forward/reverse, starting at 170°. Unwrapped heading error stayed below 0.16°; full-circle endpoint error stayed below 0.97 cm.
- Requests at 100% and forced ±100000 corrections respected the 440 dps wheel cap. Forward/reverse gains were 14/14 (built-in fallback), 2.0/0.7 (Blocks), and 3.5/1.2 (overrides).
- Frozen encoders raised `Recorded arc timed out` at 3.0035/8.8935 seconds against 3.000/8.890-second deadlines. Both drive targets became zero. Injected PID exceptions also stopped both motors.

## Bounds And Documented Limitations

`app/code_generator.py:490` uses a distance/speed-derived deadline, minimum three seconds; it is not a fixed no-progress watchdog. `finally` supplies cleanup.

Arbitrary PID implementations must satisfy the stated constructor/update and yaw contracts (`app/code_generator.py:721–724`). Blocking custom Python cannot be interrupted by synchronous virtual-time simulation (`app/spike_sim_runtime.py:722–726`). Stock direct-drive/turn wrap limitations are documented separately in `README.md:462–475`; generated arcs wrap their own error.

Production files remained read-only; no full suite, hardware, live server, or delegated agents.
