# Static Port Remapping And Inversion Review

## 1. High: Blocks Example Cannot Export With Any Changed Motor Port

**Locations:** `app/code_generator.py:256–260`; `hub/examples/blocks_pid.py:9–13`.

The example defines `LEFT_MOTOR = port.B`, `RIGHT_MOTOR = port.A`, then pairs those names. `_remap_ports()` correctly schedules edits to these literal assignments, but its subsequent pairing check calls `port_letter()` on `LEFT_MOTOR`/`RIGHT_MOTOR`. That resolver only knows imports, so both names resolve to `None`; export raises `ValueError: Port remapping requires literal hub.port attributes in motor_pair.pair`.

**Offline reproductions:** Load `blocks_profile()` into fresh in-memory settings; create a route containing `Movement(type="forward", distance_cm=10, speed=20)`; call `build_program(source, route, settings)` after any of these changes:

- Drive B/A → F/E.
- Swap drive B/A → A/B.
- Keep drive B/A and change only attachments C/D → E/F.
- Drive B/A → F/E with `left_inverted=True`.

All four fail with the same exception. Unchanged B/A exports successfully. Inversion alone also exports successfully. Replacing only the pairing arguments with `port.B, port.A` **in memory** allows F/E remapping plus inversion to export, isolating the blocker to static assignment aliases rather than inversion.

**Suggested correction:** Resolve simple module-level port aliases for pairing validation, with conservative reassignment checks, while preserving simultaneous AST-span replacements. Add coverage using the unchanged shipped example, chosen drive ports, attachment-only changes, and remap plus inversion.

## Verification

- `.venv/bin/python -m pytest -q tests/test_blocks_pid_example.py tests/test_pid_profiles.py::test_simultaneous_all_motor_port_remap tests/test_pid_profiles.py::test_motor_inversion_adapts_drive_attachment_and_encoder_frames`: **15 passed**. Existing remap coverage uses literal pairing arguments and misses the example's aliases.
- Baseline 10 cm route finished offline at `(0.0, 10.27, 0.0)`.
- Inversion preview trajectories were not treated as hardware evidence: the simulator's physics initialization does not consume the inversion flags. Existing fake-module coverage verifies output signs and encoder adaptation.
- Original example SHA-256 unchanged before/after probes: `cb7f78ff354d4274f2e39293b5729a822ecf0303f20e0aeb814cad3e63435401`.
- No production edits, live APIs, hardware access, or spawned agents.
