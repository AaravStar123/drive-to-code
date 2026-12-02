# Automatic Setup API Pre-Push

**Verdict: PASS**

Scope: `automatic: true` setup saves, server-side reinference, stale client mappings/calibration, desired motor preservation, and source-cap manual speeds.

## Evidence

- Three focused existing tests passed: `test_automatic_setup_needs_only_source_and_chosen_motors`, `test_uninferable_pid_does_not_modify_settings`, and `test_automatic_setup_adapts_manual_speed_defaults_to_source_cap` (`tests/test_setup_api.py`).
- An additional temporary-settings TestClient matrix passed 30 checks across source caps **1, 2, 12, 20, 40, 100**.
- Saved PID profiles matched fresh `/api/pid_infer` results despite stale submitted function names, arguments, source ports, units, constants, startup calls, and calibration. Previous custom constant overrides were cleared; unspecified calibration reverted to defaults.
- Desired drive/attachment ports, inversions, and attachment names survived reinference and settings reload. Generated programs used all four desired ports.
- Existing minimum/default speeds of 12/70 became `min(12, cap)` / `min(70, cap)`, ignoring stale submitted 99/99. Controller speed remained within the source cap.
- Syntax errors, uninferable source, and null source returned HTTP 400 with memory and persisted settings unchanged. Omitting source reused the saved source and preserved motor selections.

Reviewed `app/ui.py:261–298` and `app/settings.py:276–289`. Verification used aiohttp TestClient/TestServer with ephemeral ports and temporary settings. Production `config.json` SHA-256 remained unchanged.

**Concrete regressions: none found in this scope.**
