# Auto-PID Units / Turn Contract Review

Reviewed `app/pid_profile.py`, `app/code_generator.py`, `app/example_profiles.py`, setup mapping UI, built-in PID, blocks example, and relevant tests. Verification used offline imports and generated-code inspection; no source edits, hardware, live API, or subprocess agents. No `app/*infer*` module existed at inspection time; `analyze_source()` returns signatures/constants/ports, not unit or turn-mode evidence.

## 1. Confirmed: Relative Turn Discards Unwrapped Recorded Delta

`app/code_generator.py:617–629` initially computes `end_heading - start_heading`, then overwrites it with `target_heading - start_heading` for relative mode. An accepted right-pivot movement with start `170`, continuous end `190`, and absolute target `-170` generates `pivot(-340, 'left', 220)` at 20% with a dps profile. Recorded travel is **+20° right**.

Regression case: preserve the continuous +20° recorded delta across wrap, and test the mirrored -20° case. Also cover edited targets separately: blindly replacing every relative delta with recorded geometry would mishandle edits. Explicitly define how wrapped targets, valid measured geometry, and edited commands determine relative travel.

## 2. Verified Speed Conversion; Mixed Contracts Need Resolution

`app/code_generator.py:579–604` correctly scales at the call boundary. At 20%, offline generated forward/reverse/turn/attachment calls received:

| Profile | Forward | Reverse | Turn | Attachment |
|---|---:|---:|---:|---:|
| percent | 20 | -20 | 20 | 20 |
| dps | 220 | -220 | 220 | 200 |

This correctly distinguishes drive `MAX_DEG=1100` from attachment ceiling `1000`. Retain this integration matrix when wiring inference into generation. The single profile-wide `speed_unit` cannot describe a percent drive plus dps turn/attachment: conflicting role evidence must remain unresolved or require an adapter, rather than selecting one global unit silently.

## 3. Required Inference Test: Names Cannot Establish Units

`validate_profile()` fills omitted fields with percent/absolute (`app/pid_profile.py:33,70`), but these are defaults, not inference. Arbitrary functions with identical `(distance, speed, heading)` signatures can consume either speed unit and either heading convention. Test that opaque bodies/unknown helpers leave these decisions unconfirmed, even when familiar parameter names are present. A source swap must not inherit a previous controller’s confirmed contract as fresh evidence.

Positive control: both shipped controllers consume percent speeds and absolute turn headings (`hub/robot_pid.py:105–111`; `hub/examples/blocks_pid.py:155–164`). The downloadable blocks profile correctly combines motor-degree distances, percent speed, and absolute turns. Existing `tests/test_pid_profiles.py:104–125` covers dps reverse and an ordinary relative turn, but not the wrap case above.
