# Built-In PID Autoprofiler Compatibility

## Verdict

The built-in `hub/robot_pid.py` matches the generator's current profile contract. **No confirmed compatibility defects.** No inference implementation was present during inspection; this is a contract review, not verification of an inferred profile.

## Verified Contracts

- **Function mapping:** `drive → gyroDrive(distance, speed, target)`, `slow_drive → gyroDriveSlow(distance, speed, target)`, `turn → doubleTurn(heading, direction, speed)`, `attachment → attachmentTo(p, position, speed)`, plus `resetGyro`, `getYaw`, and `resetAttachment(p)`. Profile tokens must translate `target → heading` and `p → port`; mappings are ordered, not matched to parameter names. Preserve attachment defaults `wait=True`, `timeout=3000`. `singleTurn` is not the standard turn mapping: its second argument means wheel color, not direction. Evidence: `app/pid_profile.py:19–35`, `app/code_generator.py:465–479`, `hub/robot_pid.py:107–226`.
- **Units:** centimeters, percentage speed, absolute degree headings. Reverse uses positive distance and negative speed. Internal encoder/motor units do not change the public API units. Verified generated calls include `gyroDrive(10, -20, 0)`, `gyroDriveSlow(5, 15, 0)`, `doubleTurn(90, right, 20)`, and `attachmentTo(port.C, 90, 40)`. Evidence: `app/code_generator.py:598–634`.
- **Calibration:** all ten `CALIBRATION_KEYS` and attachment maximum match stock defaults. `Settings.validated_update` moves recognized profile constants into shared calibration/attachment settings; full export patches source constants. Verified overrides for `DEG_PER_CM=20`, `MAX_DEG=1000`, `ATT_MAX_DEG=900`, and retained custom `I_LIMIT=160`. Inference integration should use this validated update path. Evidence: `app/settings.py:169–180`, `app/code_generator.py:112–153`.
- **Entry stripping:** analysis returns exactly `startup_calls=["run5"]`. Full export disables the invocation at `hub/robot_pid.py:362`, retains its definition, and preserves `drive.pair(drive.PAIR_1, port.F, port.E)`. Evidence: `app/code_generator.py:156–237,710–720`.
- **Port inference boundary:** static analysis identifies left `F` and right `E`, but no attachment roles. Built-in profile defaults supply `C`/`D`; `D` is not evidence-derived from this source. Preserve those defaults when constructing a built-in-compatible profile.

## Verification

Ran one offline `python3 -B` assertion script using in-memory settings. Generated a mixed forward/reverse/slow/pivot/attachment/arc route, parsed and compiled exports, checked calls and startup stripping, and verified calibration normalization and patched constants. All assertions passed. Robot source and generated programs were never executed. No production files, live APIs, or hardware were changed or used.
