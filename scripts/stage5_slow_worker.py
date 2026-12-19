"""Lab-only worker entrypoint that adds latency while holding an inference slot."""

import os
import time

from worker.grpc_service import main
from worker.inference import SentimentModel

SLOW_MS = int(os.environ.get("RELAY_SLOW_MS", "0"))
if not 0 <= SLOW_MS <= 1_000:
    raise ValueError("RELAY_SLOW_MS must be in [0, 1000].")


class SlowSentimentModel(SentimentModel):
    def infer(self, items):
        if SLOW_MS:
            time.sleep(SLOW_MS / 1000)
        return super().infer(items)


if __name__ == "__main__":
    main(model_factory=SlowSentimentModel)
