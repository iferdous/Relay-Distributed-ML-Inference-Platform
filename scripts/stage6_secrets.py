"""Emit first-install lab secrets. Store output with mode 0600 outside Git."""

import json
import secrets

NAMESPACE = "relay-stage6"


def secret(name, values):
    return {"apiVersion": "v1", "kind": "Secret",
            "metadata": {"name": name, "namespace": NAMESPACE}, "stringData": values}


def s3_env(key, token):
    return {"RELAY_S3_URL": "http://relay-artifacts:8333", "RELAY_S3_BUCKET": "relay-artifacts",
            "RELAY_S3_ACCESS_KEY": key, "RELAY_S3_SECRET_KEY": token}


def main():
    password, read, write = [secrets.token_hex(24) for _ in range(3)]
    identities = [
        {"name": "relay-writer", "credentials": [{"accessKey": "relay-writer", "secretKey": write}], "actions": ["Admin"]},
        {"name": "relay-reader", "credentials": [{"accessKey": "relay-reader", "secretKey": read}],
         "actions": ["Read:relay-artifacts"]},
    ]
    print(json.dumps({"apiVersion": "v1", "kind": "List", "items": [
        secret("relay-postgres", {"POSTGRES_USER": "relay", "POSTGRES_DB": "relay", "POSTGRES_PASSWORD": password}),
        secret("relay-registry-db", {"RELAY_DATABASE_URL": f"postgres://relay:{password}@relay-postgres:5432/relay?sslmode=disable"}),
        secret("relay-artifact-reader", s3_env("relay-reader", read)),
        secret("relay-artifact-writer", s3_env("relay-writer", write)),
        secret("relay-s3-config", {"s3.json": json.dumps({"identities": identities})}),
    ]}))


if __name__ == "__main__":
    main()
