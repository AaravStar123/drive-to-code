# Python 3.14; audit/reproduce_report_examples.py; macOS; offline audit evidence.
"""Replay the explicitly selected, reviewed Python examples in the audit reports.

These demonstrate current bugs; they are not a regression suite claiming fixed
behavior. Some examples assert the defect, others print the observed result.
Each group runs in a disposable process with a wall-clock limit. No hardware
transport is constructed. Run from the repository root using .venv/bin/python.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "pid": ("agent-12-pid-tests.md", (2,)),
    "protocol": ("agent-06-protocol.md", tuple(range(1, 7))),
    "route": ("agent-03-route.md", tuple(range(1, 12))),
    "settings": ("agent-11-settings.md", tuple(range(1, 11))),
    "receiver": ("agent-07-receiver.md", (1,)),
    # Blocks 5-7 are illustrative source fragments, not standalone examples.
    "codegen": ("agent-04-codegen.md", (1, 2, 3, 4, 8, 9, 10, 11, 12, 13, 14)),
    "simulator": ("agent-08-simulator.md", tuple(range(1, 14))),
    "recorder": ("agent-02-recorder.md", (1, 2, 3)),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="*", help="Group names; omit to replay all groups")
    args = parser.parse_args()
    chosen = args.groups or list(GROUPS)
    unknown = set(chosen) - GROUPS.keys()
    if unknown:
        parser.error(f"Unknown groups: {', '.join(sorted(unknown))}")

    failures = []
    for group in chosen:
        filename, indices = GROUPS[group]
        report = ROOT / "audit" / filename
        blocks = re.findall(r"```python\n(.*?)\n```", report.read_text(), re.S)
        if max(indices) > len(blocks):
            raise ValueError(f"{report}: reproduction block layout changed")
        statements = []
        for index in indices:
            label = f"{group}: example {index}"
            statements.append(f"print({label!r}, flush=True)")
            # Share setup within a group, but isolate different reports/processes.
            statements.append(
                f"exec(compile({blocks[index - 1]!r}, "
                f"{str(report) + ':example-' + str(index)!r}, 'exec'), globals())"
            )
        print(f"\nRunning {group} ({len(indices)} examples)", flush=True)
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-c", "\n".join(statements)],
                cwd=ROOT, timeout=45, check=False,
            )
            if result.returncode:
                failures.append((group, f"exit {result.returncode}"))
        except subprocess.TimeoutExpired:
            failures.append((group, "45-second harness deadline exceeded"))
    if failures:
        for group, failure in failures:
            print(f"FAILED: {group}: {failure}", file=sys.stderr)
        return 1
    print(f"\nCompleted {len(chosen)} report groups successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
