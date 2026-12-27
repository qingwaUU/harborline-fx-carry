"""Sandbox entrypoint for the predicted.gg forex week entry.

The grader runs this file in a network-isolated Python 3.13 sandbox,
twice, and checks that /output/PREDICTED.json is byte-identical to the
bind receipt committed at the repository root.  So this program does
exactly one thing: copy PREDICTED.json from /bot to /output, unchanged.

No trading happens here.  Live orders are placed during the race window
by trade.py, run by the operator against https://api.predicted.gg; the
sandbox has no network and no secrets by design.
"""

import shutil
import sys
from pathlib import Path


def main() -> int:
    source = Path("/bot/PREDICTED.json")
    if not source.is_file():
        # Local runs (outside the grader sandbox) fall back to the copy
        # committed beside this file.  In the sandbox /bot always exists.
        source = Path(__file__).resolve().parent / "PREDICTED.json"
    if not source.is_file():
        print(f"PREDICTED.json not found at {source}", file=sys.stderr)
        return 1

    output_dir = Path("/output")
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A local machine without a writable /output: write beside the
        # repo instead so the copy logic can still be smoke-tested.
        output_dir = Path(__file__).resolve().parent / "output"
        output_dir.mkdir(parents=True, exist_ok=True)

    destination = output_dir / "PREDICTED.json"
    # copyfile copies bytes verbatim: no newline or encoding changes, so
    # the receipt signature inside the file stays valid.
    shutil.copyfile(source, destination)
    print(f"copied {source} -> {destination} ({destination.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
