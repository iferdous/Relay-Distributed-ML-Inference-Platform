# Stage 8 release traffic and recovery

The matched local run sent a 25% embedding canary through two gateways. In the decision window **55 of 225 requests (24.4%)** went to v3. All 55 matched the private golden vector, as did all 170 v1 controls. Candidate p95 was 84.8 ms and stable p95 was 55.3 ms. The registry promoted v3 and both gateways served it as stable. All 333 requests in the complete healthy experiment returned HTTP 200.

## How long did both gateways take to switch?

| Trigger | Gateway A | Gateway B | Both confirmed | Command round trip |
|---|---:|---:|---:|---:|
| Promote healthy v3 | 4.552 s | 3.707 s | **4.552 s** | 0.135 s |
| Operator reverts promoted v3 to v1 | 3.198 s | 3.037 s | **3.198 s** | 0.122 s |
| Policy rolls back a failing 25% canary | 3.588 s | 2.682 s | **3.588 s** | 0.144 s |
| Independent Linux CI candidate-failure drill | 3.302 s | 3.602 s | **3.602 s** | See archived receipt |
| Linux CI candidate-failure repeat | 3.544 s | 3.857 s | **3.857 s** | 0.104 s |

Local A and B were pods ending in `mllgw` and `ns4vt`. The CI row uses its own two pods. Each measurement starts just before the authorized client invokes the operator command. It stops for a gateway when a request started after that invocation **completes with the new revision, expected served version, and correct vector**. These are observed upper bounds on route installation. They include control-plane reconciliation, discovery, probe spacing and prediction latency. They are individual lab observations.

Nine requests started after the manual rollback command still selected the former v3 release before both gateways converged. During the candidate-failure rollback, five requests started after the command still selected the failing candidate. Both local tests then returned 26 consecutive correct v1 responses across the two gateways in an eight-second verification interval.

## Fault detection and admission

The local fault removed eligible endpoints from the candidate Service. The operator started the decision **4.480 s** after initiating withdrawal. Five of five assigned candidate requests failed, while all ten assigned stable requests succeeded with 56 ms p95. Fast candidate errors had a 7.2 ms p95. Error rate triggered the rollback. Including detection, the interval from fault initiation to confirmation on both gateways was **8.068 s**. Linux CI observed five failed candidate samples, twenty successful controls and a 7.384 s detection interval. [Independent Linux workflow](https://github.com/iferdous/Relay-Distributed-ML-Inference-Platform/actions/runs/50704955200)

## Rollback with a disconnected gateway

During weighted exposure, the isolated gateway served eight correct stable predictions in the sampled interval starting seven seconds after discovery access was withdrawn. It assigned no candidate requests in that interval. Prometheus recorded the lease-expiry alert firing.

After restoring discovery and promoting v3, a second withdrawal left one gateway serving its cached promoted version. During the revert, the connected gateway confirmed v1 at **1.139 s**. The stale gateway served one old-version response before the operator confirmed its removal from the Kubernetes Service at **1.255 s**. Four direct checks on the remaining gateway then returned v1. After discovery was restored, the excluded gateway confirmed v1 on revision 44044 at **5.853 s** from the command. Only then did the operator return it to the Service. These timings include the deliberate operator intervention and polling intervals.

The archive also retains two unsuccessful isolation attempts. The first correctly held promotion when the stable control missed its latency and success thresholds. The second excluded the stale gateway, then failed to confirm recovery because the test had changed a label that also governed worker access. The successful repeat used an independent Service selector while preserving the role label used by the network policy.

## Earlier gate outcomes

| Trial | Stable window | Candidate window | Decision |
|---|---|---|---|
| Higher offered load, two stable workers and one candidate | 204/209 correct, p95 290.6 ms | 62/63 correct, p95 211 ms | Held at zero exposure because the control missed its gate |
| Lower rate, same unequal pool sizes | 175/176 correct, p95 102.4 ms | 50/50 correct, p95 228.8 ms | Rolled back because the candidate exceeded stable p95 by more than 100 ms |

The second run ended after the rejection, before measuring propagation. Both earlier runs are included in the archive. The matched experiment used two warm workers per version and the same release gates. Empty observation evidence also produced a durable hold. The registry controller restarted during healthy observation, and replaying identical operations returned their original receipts. Conflicting operation reuse, stale revisions and candidate retirement during retention were rejected.

## Method and evidence

Local topology was one Linux ARM64 kind node on an Apple M3, Docker 29.5.2 with eight vCPUs and 7.75 GiB, two Go gateways, CPU ONNX workers, PostgreSQL and SeaweedFS. Native Python pinned one loopback port-forward per gateway. The higher-load trial allowed one request per gateway every 250 ms. The matched healthy and fault trials used a 600 ms interval, staggered by 300 ms. The successful isolation trial used 850 ms per gateway, staggered by 425 ms. A slow response delays the next issue. Client latency includes the port-forward path.

The model was FP32 MiniLM, fixed 128-token input and a 384-component normalized output. The two release labels used the **same verified bundle**. The private gRPC probe compared their outputs before admission. The candidate outage withdrew endpoints while keeping the stable pool warm. This measures routing and release recovery independently of changes to model quality. Sentiment's existing HPA remained enabled.

Extract the archive on SSK and run the same audit against any experiment directory:

```sh
mkdir -p .relay/stage8/replay
tar -xzf benchmarks/stage8/raw-evidence.tar.gz -C .relay/stage8/replay
python3 scripts/audit_stage8.py .relay/stage8/replay/matched-fault
```

[Raw observations](raw-evidence.tar.gz) · [SHA-256 checksum](raw-evidence.tar.gz.sha256) · [Recomputed results](summary.json) · [Operator runbook](../../deploy/stage8/README.md)
