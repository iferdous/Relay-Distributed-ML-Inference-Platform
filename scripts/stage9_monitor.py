"""Run a local drift monitor against the dedicated two-gateway kind lab."""

import subprocess
import sys
from pathlib import Path

from stage6_e2e import ROOT, forward, names


def main():
    log_dir = ROOT / ".relay/stage9/monitor"
    log_dir.mkdir(parents=True, exist_ok=True)
    with forward(log_dir):
        sources = []
        for i, name in enumerate(names("relay.dev/role=gateway")):
            sources.extend(("--source", f"{name}=http://127.0.0.1:{19160 + i}"))
        subprocess.run(
            [sys.executable, "-m", "drift.observer", *sources, *sys.argv[1:]],
            cwd=Path(ROOT),
            check=True,
        )


if __name__ == "__main__":
    main()
