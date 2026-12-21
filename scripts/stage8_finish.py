"""Release rollout ownership after its durable two-minute rollback window."""

import time
from datetime import UTC, datetime

from stage6_e2e import operator


def finish():
    history = operator("rollout-history", "--model", "embedding")
    if not history or history[-1]["State"] == "finished":
        return
    result = history[-1]
    if result["State"] not in {"rolled_back", "promoted"}:
        raise RuntimeError(
            f"Cannot finish {result['State']}; review the active rollout."
        )
    elapsed = (datetime.now(UTC) - datetime.fromisoformat(result["At"])).total_seconds()
    time.sleep(max(0, 121 - elapsed))
    return operator(
        "rollout",
        "--action",
        "finish",
        "--model",
        "embedding",
        "--expected",
        str(result["Revision"]),
        "--operation",
        f"finish-{result['Revision']}",
    )


if __name__ == "__main__":
    print(finish())
