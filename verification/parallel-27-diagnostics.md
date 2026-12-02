# Diagnostics Review

Scope: `app/diagnostics.py`, `app/web/diagnostics.js`, and supporting inventory/reset/settings paths. Static review plus two tiny in-memory checks; no hardware, live API, browser, or production edits.

## 1. P2 — Missing Attachments Can Be Reported Successfully Zeroed

**Evidence:** `app/diagnostics.py:60,72–81` checks global freshness and activity but never checks the selected attachment's `present` value. The browser enforces presence (`app/web/diagnostics.js:46`), but the backend does not. `hub/receiver.py:231–242` skips missing motors and still acknowledges success.

**Verification:** An in-memory controller with fresh telemetry and `att1=NO_MOTOR` returned `can_zero=True`. Calling `zero_motor(controller, 0)` invoked stop, reset, refresh, and emitted “current encoder position set to zero.” This can occur with direct requests or a motor disappearing between display and click.

**Fix:** Reject zeroing unless the selected attachment is present and fresh; make an explicitly targeted receiver reset fail when that motor is absent.

## 2. P2 — Failed Polls Leave Live Readings And Zero Buttons Enabled

**Evidence:** `app/web/diagnostics.js:54–59` only changes the age caption on failure. It retains the previous snapshot, freshness styling, and `can_zero`; there is no local expiry timer. Refresh failures likewise only show a toast (`63–66`).

**Verification:** Executed the script in Node with an in-memory DOM/API stub. After a successful fresh snapshot, then a rejected diagnostics poll, the zero button remained enabled (`disabled=false`) while the caption became “App connection unavailable.” Encoder cards retain their live appearance indefinitely during continued failures. The backend freshness guard still protects against stale zero requests.

**Fix:** Expire the displayed snapshot using elapsed receipt time and mark controls/readings stale on communication failure.

## 3. P2 — Shared Inventory Timestamp Can Keep Removed Motors Fresh

**Evidence:** `app/robot_connection.py:214–218` merges notifications using `self.motors.update(st.motors)` and refreshes one timestamp for battery, motor, or IMU updates. `app/diagnostics.py:25–27,43,48–58` treats cached unassigned entries as present and uses that shared timestamp for their freshness and battery freshness.

**Consequence:** An unassigned motor observed once can remain “present” with a fresh-looking old position after it disappears from later inventories, while unrelated notifications continue. Battery readings can similarly inherit freshness from motor/IMU updates without a new battery sample.

**Fix:** Track receipt times per measurement/port and process inventory removal according to notification semantics.

## Port Changes

Diagnostics rebuilds role-to-port mapping from current settings (`diagnostics.py:33–38`); the frontend polls on settings events (`diagnostics.js:88`). Connected port changes are rejected by `Controller.save_settings` (`controller.py:910–925`). No automatic port reassignment was found in the reviewed diagnostics paths.
