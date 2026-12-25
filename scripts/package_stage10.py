"""Export only the reproducible Stage 10 evidence. Local credentials stay out of the bundle."""

import argparse
import gzip
import hashlib
import io
import tarfile
from pathlib import Path

from audit_stage10 import POLICY, load

CAPACITY_FILES = (
    "gateway-0-before.prom",
    "gateway-1-before.prom",
    "gateway-0-after.prom",
    "gateway-1-after.prom",
    "k6.log",
    "metrics.json.gz",
    "profile.json",
    "summary.json",
    "timeline.jsonl",
)
INCIDENT_FILES = (
    "incident.json",
    "k6.log",
    "metrics.json.gz",
    "pods.json",
    "probes.json",
    "summary.json",
    "warmup.log",
)


def items(plan):
    yield Path("capacity/manifest.json")
    yield Path("reliability/manifest.json")
    for i, order in enumerate(plan["orders"], 1):
        for mode in order:
            pair = Path("capacity") / f"pair-{i}"
            yield pair / f"{mode}-startup.json"
            yield pair / f"{mode}-warmup.log"
            for name in CAPACITY_FILES:
                yield pair / mode / name
    for trial in plan["reliability"]["scenarios"]:
        for name in INCIDENT_FILES:
            yield Path("reliability") / trial / name
    yield Path("release/events.json")
    yield Path("release/requests.jsonl")
    yield Path("release/audit.json")
    yield Path("drift/run.json")
    yield Path("drift/audit.json")


def package(source, target):
    optional = []
    held = source / "release-held"
    if held.is_dir():
        optional.extend(
            Path("release-held") / name
            for name in ("events.json", "requests.jsonl", "audit.json")
        )
    baseline = source / "baseline"
    if baseline.is_dir():
        optional.extend(
            Path("baseline") / name
            for name in ("manifest.json", "summary.json", "steady.csv")
        )
        optional.extend(
            Path("baseline/rate-004-trial-1") / name
            for name in (
                "metrics.json.gz",
                "summary.json",
                "gateway-before.prom",
                "gateway-after.prom",
                "worker-before.prom",
                "worker-after.prom",
                "k6.log",
                "warmup.log",
            )
        )
    eligible = sorted([*items(load(POLICY)), *optional])
    for p in eligible:
        if not (source / p).is_file():
            raise FileNotFoundError(source / p)
    with (
        target.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w") as archive,
    ):
        for p in eligible:
            data = (source / p).read_bytes()
            entry = tarfile.TarInfo(p.as_posix())
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    target.with_suffix(target.suffix + ".sha256").write_text(
        hashlib.sha256(target.read_bytes()).hexdigest() + "  " + target.name + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    package(args.raw, args.archive)
