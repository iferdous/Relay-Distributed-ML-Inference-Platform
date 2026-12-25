# Run and record Relay

For the final replay use the [Stage 10 runbook](../deploy/stage10/README.md). With Docker stopped, the standalone console still shows the recorded comparison under **Benchmark lab → Final study**.

## Fastest path

The [quick start](../README.md#quick-start) runs one real sentiment worker. The console's recorded trial explorer runs without Docker. Install Node.js 22 with npm and Python 3.12+, then run:

```sh
npm --prefix dashboard ci
npm --prefix dashboard run build
python3 dashboard/server.py --gateway-port 8080
```

Open **http://127.0.0.1:8170**. Use Benchmark lab to filter measured configurations. Playground calls the Compose gateway when it is running. Live telemetry, inventory and cluster events require the full Kubernetes lab. Version selection is server-controlled. The playground reports the actual release in the response.

## Full local lab

Prerequisites are Docker, kind 0.33.0, kubectl, Python, Node/npm, network for pinned images and artifacts, and an available 8-CPU Docker VM comparable to the reference lab. Start from the repository root. Use these provisioning steps on a fresh lab. For an existing configured Stage 7 lab, go directly to `bash scripts/console.sh`.

```sh
bash scripts/stage6_up.sh
bash scripts/stage6_models.sh
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
for model in sentiment embedding; do
  kubectl --context kind-relay-stage6 -n relay-stage6 exec -i deploy/relay-operator -- \
    /relayctl register --model "$model" < ".relay/stage6/$model.tar"
  kubectl --context kind-relay-stage6 -n relay-stage6 exec deploy/relay-operator -- \
    /relayctl deploy --model "$model" --replicas 2 --actor local-demo
  kubectl --context kind-relay-stage6 -n relay-stage6 exec deploy/relay-operator -- \
    /relayctl wait --model "$model"
done
bash scripts/stage7_up.sh
kubectl --context kind-relay-stage6 -n relay-stage6 annotate deployment/relay-sentiment-v1 relay.dev/replica-owner=hpa --overwrite
kubectl --context kind-relay-stage6 apply -f deploy/stage7/scaledobject.yaml
bash scripts/console.sh
```

The launcher builds TypeScript and binds the gateway and Prometheus forwards to loopback ports 18080 and 19090. Port 8170 serves the console. It uses a fixed namespace and kubeconfig for registry reads and events. The inventory query uses the local operator's existing permission to exec into the database pod. This is a trusted developer tool. The observer sends fixed queries, exposes no model mutations, and contains no browser-triggered load generator or failure control.

In a second terminal, verify both adapters and generate a bounded burst. The opt-in replacement checks the local kind identity and requires two ready embedding pods. Kubernetes replaces one pod while the program issues four concurrent embedding requests per wave. Each output line is an actual response summary or an operator event.

```sh
python3 scripts/console_demo.py
python3 scripts/console_demo.py --replace-worker
```

Use the [Stage 5 incident harness](../benchmarks/stage5-arm64/recovery.md) for the stricter abrupt process-kill drill and timestamped retry accounting. The console demo exercises graceful Kubernetes replacement. Live metrics update every five seconds with one-minute rate windows. Client goodput in the frozen benchmarks includes transport. The live timely counter measures completion inside the gateway. A dash means the series is missing or its denominator was zero.

## One-minute recording

| Time | Show | What to say |
|---|---|---|
| 0–8 s | Benchmark lab, 15 offered RPS | The batch scheduler spends a limited latency budget. These CPU measurements include the cases where it lost. |
| 8–18 s | Playground, one sentiment call and one embedding call | Show the request ID, serving version and actual output. |
| 18–30 s | Start the replacement demo; open Overview | Watch throughput, queue depth and executed batch size as four callers arrive together. |
| 30–42 s | Workers and recent events | Follow the embedding pod identity and Kubernetes replacement. A remaining warm replica can keep serving. |
| 42–52 s | Models | Show the digest and observed ready count. Requests remain pinned to the stable version. |
| 52–60 s | Compare peak goodput with the Stage 7 timeline | Scaling saved warm capacity. Both configurations missed the peak objective. |

For stills, use a 1440 × 900 viewport and capture the populated view. For a GIF, record the benchmark filters, one real playground submission and worker observations. Keep the recorded/live/simulation labels visible. The [captured walkthrough](media/walkthrough.gif) is a sequence of actual console views from the local lab.

## Troubleshooting and cleanup

- Model fetch or checksum error: rerun the bundle command with the same manifest. The worker requires verified files before becoming ready.
- Console reports a missing source: check `kubectl --context kind-relay-stage6 -n relay-stage6 get pods` with the documented kubeconfig. Inspect `.relay/console/relay-gateway.log` and `relay-prometheus.log` for port conflicts. Restart the launcher if its selected forwarding pod was replaced.
- No throughput immediately after startup: generate requests and allow at least two Prometheus samples. Idle histogram quantiles have no observations. Older gateway images lack timely-success and configured-cap metrics.
- Press Ctrl-C in the launcher to close the console and its forwards. Use `docker compose down` for the standalone reference. To discard a disposable lab and its PVCs, explicitly run `kind delete cluster --name relay-stage6` after saving any wanted artifacts and registry backup.

[Deployment runbook](../deploy/stage6/README.md) · [KEDA and Grafana](../deploy/stage7/README.md) · [Benchmark reproduction](performance.md)
