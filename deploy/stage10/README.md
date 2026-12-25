# Reproduce the final Relay study

The [final report](../../benchmarks/stage10/README.md) uses an isolated, one-node kind lab. The primary comparison is three pairs on the same host and workload. Each pair tries a fixed four-worker pool and the existing one-to-four-worker HPA. The order alternates. The separate reliability experiments run at four offered requests per second. Treat the single node, native load generator and Kubernetes API proxy as part of the measurement scope.

## Prepare a clean checkout

Install Docker Desktop, kind 0.33.0, kubectl, k6 2.4.0, Python 3.12+, Node 22 if using the console, and enough disk for the pinned ONNX artifacts. Run these commands from the repository root. The bootstrap explicitly uses `kind-relay-stage6`; it creates the lab if needed. Ports 18160–18161, 19160–19161, 19170 and 19180 must be available for test-local loopback forwarding.

```bash
bash scripts/stage6_up.sh
bash scripts/stage6_models.sh
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
ctl() { kubectl --context kind-relay-stage6 -n relay-stage6 exec -i deploy/relay-operator -- /relayctl "$@"; }
for model in sentiment embedding; do
  ctl register --model "$model" < ".relay/stage6/$model.tar"
  ctl deploy --model "$model" --replicas 2 --actor stage10
  ctl wait --model "$model"
done
bash scripts/stage7_up.sh
kubectl --context kind-relay-stage6 apply -f deploy/stage7/grafana.yaml
bash scripts/stage9_up.sh
ctl routes
```

If the Stage 9 lab is already configured, confirm the two gateways and both stable model versions instead of reprovisioning. The model setup verifies every artifact against its pinned manifest. Stop any Stage 8 or 9 drill or console using test ports. Run the Stage 8 retention helper after a previous completed rollout before starting another canary test. The workload uses synthetic fixtures. Run on a dedicated local node since the suite restarts test workloads and changes the sentiment Deployment's replica ownership.

## Run or rehearse

Set `PYTHON` to an interpreter with the pinned [gRPC requirements](../../proto/requirements.txt) for the private canary check. The chart scripts use Matplotlib.

```bash
bash scripts/stage10_showcase.sh .relay/stage10/my-final
```

This starts the six capacity traces, runs the four reliability cases, withdraws a candidate pool while live embedding predictions continue, and replays sentiment drift. The release and drift phases have distinct output files and policies. They do not feed the capacity cost comparison. Keep the host quiet and run experiments sequentially. The two-worker reliability stage includes no-fault control, worker drain, SIGKILL of the Python worker in its container, and gateway pod replacement. The initial condition and recorded recovery use live ready counts.

For a shorter rehearsal, run just the independent reliability stage, or skip the capacity traces while exercising the drills:

```bash
python3 scripts/stage10_reliability.py .relay/stage10/my-reliability
RELAY_SKIP_CAPACITY=1 bash scripts/stage10_showcase.sh .relay/stage10/my-demo
```

The worker and gateway controls return the sentiment Deployment to the Stage 7 policy in cleanup. The Stage 8 script restores the candidate Service selector after its fault and the retention helper finishes the operation. Stage 9 exposes observed drift independently of canary decisions. Review live results or rerun the offline audit:

```bash
python3 scripts/audit_stage10.py .relay/stage10/my-final .relay/stage10/my-final/report
python3 benchmarks/stage10/plot.py .relay/stage10/my-final --published .relay/stage10/my-final/report
```

## Walk through the evidence

1. In the console open **Benchmark lab → Final study**. Compare timely predictions and observed p95 at the same offered load, then change from the node price to the worker allocation results.
2. Use the [incident plot](../../benchmarks/stage10/recovery.png) to compare the readiness probes, request outcomes and worker replacement. Open the raw `incident.json` and note the command timestamp. Recovery requires two healthy windows, and an incident can pass that check even when a pod has yet to warm.
3. Compare the route revision and pinned versions in the [release trace](../../benchmarks/stage8/README.md). Open the [drift capture](../../benchmarks/stage9/drift-console.png) to see why long feedback tripped the policy and why sparse samples did not.
4. To run the live console alongside a rehearsal, start `RELAY_DRIFT_DB="$PWD/.relay/stage10/my-demo/drift/drift.sqlite" bash scripts/console.sh` and watch the experimental output. The live console has its own ports. Avoid using it while collecting a primary capacity measurement.

Stop console/port-forwards with Ctrl-C. On macOS, `docker desktop stop` shuts down the engine and leaves the lab, image cache and SSK artifacts available for the next start. Delete the dedicated kind cluster only when you explicitly intend to discard its local PVCs.
