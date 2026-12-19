"""Restore the local registry into a fresh database and reconcile its saved intent."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit, urlunsplit

from stage6_e2e import K, eventually, kube, names, operator

COUNTS = """SELECT json_build_object(
  'models', (SELECT count(*) FROM models), 'versions', (SELECT count(*) FROM model_versions),
  'intents', (SELECT count(*) FROM deployment_intents),
  'routes', (SELECT json_agg(json_build_array(model,version,revision) ORDER BY model) FROM stable_routes)
)"""


def sql(database, statement):
    return kube("exec", "statefulset/relay-postgres", "--", "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
                "-U", "relay", "-d", database, "-c", statement).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output.resolve()
    output.mkdir(parents=True)
    suffix = str(int(time.time()))
    db, name = f"relay_restore_{suffix}", f"relay-restore-{suffix}"
    dump = output / "registry.dump"
    with dump.open("wb") as stream:
        subprocess.run([*K, "exec", "statefulset/relay-postgres", "--",
                        "pg_dump", "-Fc", "-U", "relay", "relay"], stdout=stream, check=True)
    before = json.loads(sql("relay", COUNTS))
    kube("exec", "statefulset/relay-postgres", "--", "createdb", "-U", "relay", db)
    stop_registry = False
    created_secret = created_pod = False
    try:
        with dump.open("rb") as stream:
            subprocess.run([*K, "exec", "-i", "statefulset/relay-postgres", "--",
                            "pg_restore", "--exit-on-error", "-U", "relay", "-d", db], stdin=stream, check=True)
        restored = json.loads(sql(db, COUNTS))
        assert before == restored, (before, restored)
        # Force every observed record to demonstrate it was refreshed from Kubernetes.
        sql(db, "UPDATE observed_deployments SET condition='restored', observed_at='2000-01-01T00:00:00Z'")
        stable = operator("status", "--model", "embedding")
        operator("fetch", "--digest", stable["digest"], "--output", f"/tmp/{name}")

        # Keep the restore password out of arguments, stdout, and evidence.
        source = json.loads(kube("get", "secret/relay-registry-db", "-o", "json"))
        db_url = urlsplit(base64.b64decode(source["data"]["RELAY_DATABASE_URL"]).decode())
        secret = {"apiVersion":"v1", "kind":"Secret", "metadata":{"name":name}, "stringData":{
            "RELAY_DATABASE_URL":urlunsplit(db_url._replace(path=f"/{db}"))}}
        kube("create", "-f", "-", input=json.dumps(secret))
        created_secret = True

        current = json.loads(kube("get", "deployment/relay-registry", "-o", "json"))
        template = current["spec"]["template"]
        manifest = {"apiVersion":"v1", "kind":"Pod", "metadata":{"name":name,"labels":template["metadata"]["labels"]},
                    "spec":template["spec"]}
        manifest["spec"]["restartPolicy"] = "Never"
        manifest["spec"]["containers"][0]["envFrom"] = [{"secretRef":{"name":name}}]
        kube("scale", "deployment/relay-registry", "--replicas=0")
        stop_registry = True
        eventually(lambda: not names("relay.dev/role=registry"), "original controller did not exit")
        kube("create", "-f", "-", input=json.dumps(manifest))
        created_pod = True
        observed = eventually(
            lambda: restored_status(db),
            "the restored controller did not reobserve both ready releases and the retired version",
            seconds=60,
        )
        (output / "restore-controller.log").write_text(kube("logs",name))
        report = {"restored_database_isolated":True,"backup_bytes":dump.stat().st_size,"restored":restored,
                  "verified_artifact_sha256":stable["digest"],"reconciled":observed}
        (output / "summary.json").write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps(report,indent=2))
    finally:
        if created_pod:
            kube("delete", "pod", name, "--wait=true", "--timeout=25s")
        if stop_registry:
            kube("scale", "deployment/relay-registry", "--replicas=1")
            kube("rollout", "status", "deployment/relay-registry", "--timeout=90s")
        if created_secret:
            kube("delete", "secret", name)
        kube("exec", "statefulset/relay-postgres", "--", "dropdb", "-U", "relay", db)


def restored_status(db):
    rows = json.loads(sql(db, """SELECT json_agg(ARRAY[model,version,condition,ready::text] ORDER BY model,version)
                                  FROM observed_deployments"""))
    if {(row[0],row[1],row[2],row[3]) for row in rows} == {
        ("embedding","v1","ready","2"),("embedding","v2","retired","0"),("sentiment","v1","ready","2"),
    }:
        return rows
    return None


if __name__ == "__main__":
    main()
