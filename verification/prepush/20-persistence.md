# Persistence Pre-Push

**Verdict: PASS**

Two isolated regressions passed in **0.33s** using the project virtualenv, with pytest plugins, cache, and Python bytecode writes disabled.

- **Atomic persistence/recovery:** Injected `fsync` and `os.replace` failures preserved prior autosave bytes and deduplication state, removed temporary files, and allowed retry. Verified same-directory staging, complete payload, and successful `fsync` before replacement. Unchanged saves skipped file creation. Malformed JSON, files exceeding 5 MiB, permission errors, and incompatible-PID validation failures produced recovery warnings while retaining a usable empty controller and leaving the rejected file untouched during construction. Subsequent saves succeeded. Both New Route and Clear remained empty after restart. Repeated autosave errors were deduplicated and cleared after successful retry.
- **Exports/PID:** Same-second exports generated distinct filenames and compilable programs. Forced filename collisions raised `FileExistsError` without modifying existing content. Exact-path and symlink aliases to the original PID were rejected with unchanged source bytes. Sanitized names remained inside the temporary export directory.

Evidence: temporary `test_persistence.py` and fixtures under `/private/var/folders/cc/n2mhvtmx0gqd73tgdpv1gnkc0000gp/T/opencode/prepush-persistence.iJfUNR/`.

Production code was read-only. All test config, routes, PID copies, and exports were temporary. No full suite, hardware, live port 8765, or subagents were used. Abrupt power-loss durability was not exercised; the implementation fsyncs file contents but not the containing directory.
