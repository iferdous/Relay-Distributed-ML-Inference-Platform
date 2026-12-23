"""Collect fixed gateway windows and persist immutable scored decisions."""

import argparse
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

from drift.policy import BINS, GRACE, SCHEMA, WINDOW, read_reference, score

RETENTION = 7 * 86400
LIMIT = 65536
DDL = """
CREATE TABLE IF NOT EXISTS sources (
 start INTEGER NOT NULL, source TEXT NOT NULL, version TEXT NOT NULL, schema TEXT NOT NULL,
 aggregate TEXT NOT NULL, PRIMARY KEY(start, source, version, schema)
);
CREATE TABLE IF NOT EXISTS windows (
 start INTEGER NOT NULL, version TEXT NOT NULL, report TEXT NOT NULL,
 PRIMARY KEY(start, version)
);
CREATE TABLE IF NOT EXISTS alerts (
 key TEXT PRIMARY KEY, opened INTEGER NOT NULL, recovered INTEGER, evidence TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sealed(start INTEGER PRIMARY KEY);
"""


def latest_closed(now):
    return int(now - GRACE) // WINDOW * WINDOW - WINDOW


def fetch(url, start):
    with urlopen(
        f"{url.rstrip('/')}/drift/v1/windows?start={start}", timeout=2
    ) as reply:
        payload = reply.read(LIMIT + 1)
        if len(payload) > LIMIT:
            raise ValueError("drift snapshot exceeds the limit")
        return json.loads(payload)


def validate(snapshot, start):
    if (
        snapshot["schema"] != SCHEMA
        or snapshot["seconds"] != WINDOW
        or snapshot["start"] != start
        or snapshot["boot_at_unix_ns"] > start * 10**9
        or snapshot["last_loss_window"] >= start
        or snapshot["pending"]
        or not snapshot["boot"]
    ):
        raise ValueError("snapshot lacks a complete, compatible gateway window")
    versions = snapshot["versions"]
    if not isinstance(versions, dict) or len(versions) > 8:
        raise ValueError("invalid version inventory")
    for version, row in versions.items():
        if not re.fullmatch(r"v[1-9][0-9]{0,8}", version) or set(row) != {
            "offered",
            *BINS,
        }:
            raise ValueError("unexpected version or aggregate fields")
        if type(row["offered"]) is not int or row["offered"] < 0:
            raise ValueError("invalid eligible count")
        for name, bins in BINS.items():
            counts = row[name]
            if len(counts) != len(bins) or any(
                type(x) is not int or x < 0 for x in counts
            ):
                raise ValueError("invalid histogram")
    return versions


def collect(sources, start):
    def capture(source):
        try:
            data = fetch(sources[source], start)
            if data.get("pending"):
                time.sleep(0.05)
                data = fetch(sources[source], start)
            return data
        except (OSError, ValueError):
            return None

    with ThreadPoolExecutor(max_workers=min(len(sources), 8)) as pool:
        return dict(zip(sources, pool.map(capture, sources), strict=True))


def open_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=2)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(DDL)
    return con


def seal(con, start, snapshots, reference):
    """Commit accepted source aggregates, scores and alert history together."""
    with con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM sealed WHERE start=?", (start,)).fetchone():
            return [
                json.loads(row[0])
                for row in con.execute(
                    "SELECT report FROM windows WHERE start=? ORDER BY version",
                    (start,),
                )
            ]
        latest = con.execute("SELECT max(start) FROM sealed").fetchone()[0]
        if latest is not None and latest > start:
            raise ValueError("historical windows after the scoring cursor are closed")
        available = {}
        boots = set()
        for source, data in snapshots.items():
            try:
                versions = validate(data, start)
                if data["boot"] in boots:
                    raise ValueError("duplicate gateway process")
                boots.add(data["boot"])
                available[source] = versions
            except (KeyError, TypeError, ValueError):
                continue
        observed = {reference["version"]}
        for source, versions in available.items():
            for version, counts in versions.items():
                observed.add(version)
                con.execute(
                    "INSERT INTO sources VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET aggregate=excluded.aggregate",
                    (start, source, version, SCHEMA, json.dumps(counts)),
                )
        reports = []
        for version in sorted(observed):
            counts = {name: [0] * len(bins) for name, bins in BINS.items()}
            offered = 0
            for versions in available.values():
                if (row := versions.get(version)) is not None:
                    offered += row["offered"]
                    for name in BINS:
                        counts[name] = [
                            a + b for a, b in zip(counts[name], row[name], strict=True)
                        ]
            prior = con.execute(
                "SELECT report FROM windows WHERE version=? ORDER BY start DESC LIMIT 1",
                (version,),
            ).fetchone()
            previous = json.loads(prior[0]) if prior else {}
            if previous.get("reference_id") != reference["id"]:
                previous = {}
            report = score(
                start,
                version,
                counts,
                offered,
                len(available),
                len(snapshots),
                reference,
                previous,
            )
            report["missing_sources"] = sorted(set(snapshots) - available.keys())
            if report["alert"]:
                a = report["alert"]
                updated = {**a, "last_observation": start}
                con.execute(
                    "INSERT INTO alerts VALUES(?,?,NULL,?) ON CONFLICT(key) DO UPDATE SET evidence=excluded.evidence",
                    (a["key"], start, json.dumps(updated)),
                )
            if report["recovered"]:
                con.execute(
                    "UPDATE alerts SET recovered=? WHERE key=?",
                    (start, previous["alert"]["key"]),
                )
            con.execute(
                "INSERT INTO windows VALUES(?,?,?)",
                (start, version, json.dumps(report)),
            )
            reports.append(report)
        con.execute("INSERT INTO sealed VALUES(?)", (start,))
        expired = start - RETENTION
        for table in ("sources", "windows", "sealed"):
            con.execute(f"DELETE FROM {table} WHERE start<?", (expired,))
        con.execute("DELETE FROM alerts WHERE recovered<?", (expired,))
        return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        action="append",
        required=True,
        help="name=http://host:port on the private metrics plane",
    )
    parser.add_argument("--db", type=Path, default=Path(".relay/stage9/drift.sqlite"))
    parser.add_argument(
        "--once",
        action="store_true",
        help="seal the most recent eligible window and exit",
    )
    args = parser.parse_args()
    sources = dict(item.split("=", 1) for item in args.source)
    if len(sources) != len(args.source) or not all(sources.values()):
        parser.error("supply one distinct name per metrics endpoint")
    ref = read_reference()
    last = None
    with closing(open_db(args.db)) as con:
        while True:
            start = latest_closed(time.time())
            if start != last or args.once:
                # A suspended observer publishes a gap instead of backfilling older decisions.
                reports = seal(con, start, collect(sources, start), ref)
                print(json.dumps(reports), flush=True)
                last = start
            if args.once:
                return
            time.sleep(1)


if __name__ == "__main__":
    main()
