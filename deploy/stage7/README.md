# Worker autoscaling in Kubernetes

Stage 7 adds KEDA, Prometheus, kube-state-metrics and a Grafana dashboard to the Stage 6 kind lab. The applied policy targets the `relay-sentiment-v1` worker Deployment. The manifest identifies the exact model and version so load from the embedding workers stays outside this policy.

## Policy

The gateway exposes two distinct live work counts for each model version. Queued items remain in the bounded scheduler, while in-flight items hold an active dispatch reservation. A canceled queued request no longer contributes to queue pressure. Queue age is a separate diagnostic. Valid public demand is counted after schema validation and version selection and before admission. A rejected valid request counts once, while internal retries and health checks stay out of the demand counter.

KEDA exposes two external metrics of type `AverageValue`. With a complete pair of gateway scrapes, the HPA takes the larger of these recommendations before its tolerance, rate limits and stabilization apply.

```text
ceil(16-second valid requests/sec ÷ 6 requests/sec per worker)
ceil(10-second average of queued items + in-flight items ÷ 1.5 items per worker)
```

The pressure target gives headroom below each replica's two execution slots. It measures items, and batches can contain multiple items in a slot. The demand target is 75% of the highest repeatable passing rate in the one-worker capacity sweep. Prometheus calculates a counter rate for each gateway before aggregating. Coverage requires two successful gateway scrapes, fresh route discovery, and the expected model gauges. Quiet traffic gives numeric zero. An absent gateway or stale route yields an empty metric and KEDA uses its fallback. The fallback keeps at least two replicas or holds a larger existing count.

The HPA keeps 1–4 workers, adds up to two replicas per 10 seconds, and removes at most one per 10 seconds after a 35-second downscale stabilization window. The control plane evaluates the HPA periodically. Newly requested pods only contribute serving capacity after their artifact is verified, ONNX warms, and both Kubernetes and the gateway consider the endpoint ready.

## Ownership

The Stage 6 registry owns the workload template and fixed replica count. To enable scaling, hand off the count *before* creating the ScaledObject.

```sh
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
kubectl -n relay-stage6 annotate deployment/relay-sentiment-v1 relay.dev/replica-owner=hpa
kubectl apply -f deploy/stage7/scaledobject.yaml
kubectl -n relay-stage6 describe hpa relay-sentiment-v1
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl status --model sentiment
```

While the annotation is present, template updates preserve the HPA's current replica value using Kubernetes resource-version checks. The registry reports that value as `desired_replicas` and shows `replica_owner: hpa`. The `replicas` field remains the stored fixed intent. An autoscaled worker deployment must return to fixed ownership before it can retire.

To return to fixed replicas, remove the ScaledObject, wait for the generated HPA to be deleted, then remove the ownership annotation and specify the desired fixed count.

```sh
kubectl -n relay-stage6 delete scaledobject relay-sentiment-v1
kubectl -n relay-stage6 wait --for=delete hpa/relay-sentiment-v1 --timeout=60s
kubectl -n relay-stage6 annotate deployment/relay-sentiment-v1 relay.dev/replica-owner-
kubectl -n relay-stage6 exec deploy/relay-operator -- /relayctl deploy --model sentiment --replicas 4
```

## Reproduce the experiments

Keep a warm sentiment release and two ready gateways in the [Stage 6 kind lab](../stage6/README.md). Run the commands from the checkout with kind and k6 available. The bootstrap verifies the KEDA release manifest checksum, imports the Stage 7 images into kind and starts the monitoring services.

```sh
bash scripts/stage7_up.sh
python3 scripts/run_stage7.py calibrate .relay/stage7/local-calibration
python3 scripts/run_stage7.py compare .relay/stage7/local-comparison
python3 scripts/audit_stage7.py .relay/stage7/local-comparison .relay/stage7/local-comparison/audit.json
python3 scripts/stage7_faults.py .relay/stage7/local-faults
```

The fixed arm starts with four warm workers. The autoscaled arm starts at one and runs the same open-arrival trace and 400 ms request deadline. Both arms alternate requests across the same two gateways. The harness reconciles k6's issued requests against gateway pre-admission demand and logs every sampled desired, ready, scheduled and pending count. Its supplemental drills remove one and then both gateway scrape targets, and cordon the single lab node under traffic to expose truly unschedulable pods. Each drill restores the affected resource.

## Dashboard

```sh
kubectl -n relay-stage6 create configmap relay-scaling-dashboard --from-file=deploy/stage7/dashboard.json --dry-run=client -o yaml | kubectl apply --server-side -f -
kubectl apply -f deploy/stage7/grafana.yaml
kubectl -n relay-stage6 port-forward --address 127.0.0.1 svc/relay-grafana 13000:3000
```

Open `http://127.0.0.1:13000/d/relay-autoscaling`. The dashboard shows demand, successful throughput, HTTP latency and errors, queue age, pressure, desired and ready replicas, and worker CPU and resident memory. Grafana is a local viewer available through kubectl port-forwarding. Prometheus retains one day of lab data in its pod volume. The experiment harness exports the durable evidence to `.relay/stage7`.

[KEDA Prometheus scaler](https://keda.sh/docs/2.21/scalers/prometheus/) · [KEDA fallback settings](https://keda.sh/docs/2.21/reference/scaledobject-spec/) · [Kubernetes HPA algorithm](https://kubernetes.io/docs/concepts/workloads/autoscaling/horizontal-pod-autoscale/)
