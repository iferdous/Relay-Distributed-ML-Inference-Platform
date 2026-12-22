# Repository audit

Baseline revision `58b12bd` contains 134 commits through Stage 7. The audit traced the HTTP and protobuf contracts into validation, batch selection, replica reservation and worker execution, then followed registry intents through rollout, route publication and live discovery. The seven stage workflows validate progressively larger topologies. Frozen archives preserve the binaries' provenance, client results and failure timelines. Each stage walkthrough mixes design intent and acceptance checks. Use measured reports for outcomes.

| Status | Evidence |
|---|---|
| Implemented | Two CPU adapters, static Compose and live Kubernetes pools, immutable release registration, stable route activation, bounded retry, HPA ownership and recovery checks. [Serving](../gateway/README.md) · [Registry](../deploy/stage6/README.md) |
| Limited | HPA targets one model/version. Gateway reservations are local, native inference can outlive a canceled call, storage has one instance per dependency, and readiness can be green when only one model is routable. [Operating limits](architecture.md) |
| Planned | Weighted rollout, drift detection, independent node failure tests and billed cost per million predictions. Stage 10's three-repeat matrix remains outstanding. |
| Evidence boundary | One host, synthetic text, FP32 CPU serving. No production traffic, measured monthly uptime or cloud bill. The Stage 4 CPU comparison regressed under several loads. |

The showcase adds a loopback observer outside both serving planes. Review concerns included unbounded UI history, accidentally forwarding arbitrary requests to cluster services, conflating all-outcome latency with successful latency and representing lost telemetry as zero. The console limits queries and response sizes and preserves missing values. The data plane retains its existing smoke, race, deadline, protocol, cancellation and lifecycle tests. There is no repository-wide license file. Upstream model terms are recorded in their manifests.

Stage 8 adds weighted canary routing and operator-verified rollback to the historical baseline above. [Stage 8 evidence](../benchmarks/stage8/README.md)
