# Relay on Kubernetes

The lab uses a single-node kind cluster with a dedicated `relay-stage6` namespace. PostgreSQL stores registration metadata, desired state, observed state, and stable route revisions. SeaweedFS stores immutable tar bundles under their SHA-256. Two gateway replicas read the same routing snapshot independently and watch Kubernetes EndpointSlices. The operator and controller use separate pods and service accounts.

```mermaid
flowchart LR
    Operator["relayctl via Kubernetes exec"] --> Postgres["PostgreSQL registry"]
    Operator --> S3["SeaweedFS S3"]
    Postgres --> Controller["Go reconciler"]
    Controller --> Deployments["Versioned worker Deployments"]
    Controller --> Routes["Stable route ConfigMap"]
    S3 --> Init["Verified worker init"]
    Init --> Deployments
    Deployments --> Slices["Ready EndpointSlices"]
    Slices --> Gateway["Two Go gateways"]
    Routes --> Gateway
    Gateway --> Deployments
```

## Start the lab

Use Docker, kind 0.33.0, a compatible kubectl, and Python 3.12 or later. The bootstrap writes the kubeconfig and generated credentials into `.relay/stage6` and preserves the current kubectl context. Apply the manifests through the bootstrap script. It imports the three image tags it builds locally into the pinned Kubernetes 1.35.8 node. The PostgreSQL and SeaweedFS images are pinned by OCI index digest.

```sh
bash scripts/stage6_up.sh
bash scripts/stage6_models.sh
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
```

If reusing an existing model archive, the packer checks every file against the checked-in manifest. It writes a deterministic tar containing the manifest and the four files required by the adapter. The database records source provenance, the schema and preprocessing revisions, the bundle digest, and the stage's CPU resource profile. Release labels such as `v2` identify serving versions and can refer to previously registered identical bytes.

## Operate a model version

Use a Kubernetes identity authorized to exec into the operator pod. Use your operator identity as the audit label. Model artifacts have one authorized upstream repository per adapter. Registration publishes the tar to S3 before inserting the immutable version row. Concurrent registrations are protected by the PostgreSQL uniqueness constraint. A failed metadata write can leave an unreferenced object, so the lab retains bundles and applies no garbage collection.

```sh
kubectl -n relay-stage6 exec -i deploy/relay-operator -- /relayctl register --model sentiment < .relay/stage6/sentiment.tar
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl deploy --model sentiment --replicas 2 --actor operator
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl wait --model sentiment
kubectl -n relay-stage6 exec -i deploy/relay-operator -- /relayctl register --model embedding < .relay/stage6/embedding.tar
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl deploy --model embedding --replicas 1 --actor operator
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl routes
kubectl -n relay-stage6 port-forward --address 127.0.0.1 svc/relay-gateway 18080:8080
```

Send `{"text":"The service was excellent."}` to `POST /v1/models/sentiment/predict` for a sentiment label and confidence, or to `POST /v1/models/embedding/predict` for a 384-dimensional normalized MiniLM vector. Predictions report the stable version selected at ingress. The first warm version of each model becomes stable. Use `relayctl status --model embedding --version v1` to inspect its desired and processed generations, ready and pending replicas, deployment condition, and stable revision. Use `activate` to switch a model's stable version to a recently observed warm release. The former stable version becomes retained. `retire` scales an idle eligible version to zero and protects stable and retained releases. Its bytes remain in storage.

## Discovery and failure behavior

The controller serializes changes to one model at a time with PostgreSQL row locks. It checks the latest desired generation before changing cluster resources. A worker loads and verifies its S3 bundle into an ephemeral volume before inference starts. Kubernetes readiness follows the model's gRPC health state. Startup and liveness check the process, and the worker's bounded shutdown window drains active calls. Resource names and selectors isolate each model-version pair during rollouts.

Each gateway reads the route ConfigMap, lists the selected EndpointSlices and watches from the list resource version. It relists after watch termination and rejects missing readiness, unserving or terminating endpoints. A second gRPC readiness check validates the endpoint's model, version, schema and tensor width. Membership changes remove stale replicas from new scheduling and drain their channels. Snapshot age and freshness are visible at `/metrics`. The gateway reports ready when at least one model has a reachable warm replica. The route response itself depends on that model's own capacity.

A PostgreSQL outage blocks operator writes. The independent serving plane continues to use the route ConfigMap and reachable workers. A Kubernetes discovery outage allows cached membership for 20 seconds since the last successful refresh, then returns HTTP 503 while gateway liveness remains healthy. Both cases are exercised by the end-to-end script.

The lab uses ClusterIP services and loopback kubectl port-forwarding through the authenticated Kubernetes API. The worker has no Kubernetes token and receives S3 read-only credentials. The gateway has namespaced EndpointSlice list/watch and permission to read the routing ConfigMap. The reconciler can manage namespaced Deployments and create worker Services because names are derived from intents. Kubernetes NetworkPolicy objects describe the permitted backend paths. A production deployment needs an enforcing CNI, private S3/PostgreSQL transport configuration, and TLS termination for any external ingress. The lab stores one instance of each stateful dependency on local PVCs.

## Reproduce and restore

Run the full drill against a fresh lab. It writes its raw output under the ignored `.relay` directory.

```sh
python3 scripts/stage6_e2e.py .relay/stage6/local-e2e
python3 scripts/stage6_restore.py .relay/stage6/local-restore
```

The restore drill writes a custom PostgreSQL dump, restores it into a disposable database, compares metadata and stable route revisions, and verifies a model reachable by its restored digest. It pauses the original reconciler while a temporary reconciler processes the restored snapshot against the lab. The temporary database and credentials are removed at the end, and the original reconciler resumes. Retain the backup alongside the content-addressed object data to restore a different environment.

[Kubernetes EndpointSlice conditions](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/) · [Probe behavior](https://kubernetes.io/docs/concepts/workloads/pods/probes/) · [SeaweedFS S3 setup](https://github.com/seaweedfs/seaweedfs/wiki/Quick-Start-with-weed-mini)
