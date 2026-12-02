# Async PID / Generated Runloop Review

Scope: async function metadata and argument defaults, generated execution, and attachment-startup interaction. Read `app/pid_profile.py`, relevant `app/code_generator.py` paths, setup function suggestions, defaults, and `tests/test_pid_profiles.py`. Two reproduced findings; no production changes or hardware/API access.

## 1. Rebound Runloop Import Is Reused Without Validation

**Location:** `app/code_generator.py:520–527, 670–672, 750–751`.

Dependency resolution reuses an import alias from the AST even when module initialization subsequently overwrites that name. Unlike mapped PID functions, dependencies receive no final-binding check. The exporter accepts the source and produces a program that fails before running the route.

**Minimal repro source:**

```python
import runloop
runloop = 7
async def travel(distance, speed, heading):
    pass
```

Map drive to `travel`, disable gyro reset and both attachment startup modes, then export a one-centimetre forward route. Execute with an offline `runloop` stub whose `run` is `asyncio.run`. Observed: `AttributeError: 'int' object has no attribute 'run'` at the generated entrypoint.

**Fix direction:** use a freshly allocated generated import alias, or establish that the reused module binding survives initialization. Add an async export regression with an overwritten runloop alias.

## 2. Absolute Attachment Startup Blocks the Async Scheduler

**Location:** `app/code_generator.py:360–398, 543–560`.

Even when the generated route is async, its attachment-startup helper remains synchronous and uses `time.sleep_ms(10)` throughout positioning. An async PID's already-scheduled peer tasks cannot run during this phase; a stalled attachment can monopolize execution until the configured timeout (5,000 ms by default, per attachment).

**Minimal repro:** map an `async def travel(distance, speed, heading)` drive function; disable gyro reset; set attachment 1 to absolute startup at 30° and attachment 2 to none. Stub motor calls so each `run` advances the angle by 10°, and stub the clock. In the runloop stub, schedule a peer coroutine with `asyncio.create_task(peer())`, then await the generated route. Record whether the peer ran in each startup sleep.

**Observed:** all three startup sleeps reported the peer had not run; the drive completed before that peer executed. These were entirely offline module stubs.

**Fix direction:** emit and await an async startup helper using `runloop.sleep_ms` when generating an async route. Verify concurrent task progress during positioning, plus timeout cleanup.

## Verification

`pytest -q tests/test_pid_profiles.py -k 'async_custom or startup or python_defaults'`: **13 passed, 57 deselected**. Existing async coverage disables attachment startup through `custom()`; startup tests use synchronous PID functions, leaving the combined case uncovered.
