# Stage 6 Kubernetes verification

The fresh ARM64 kind cluster ran two gateway replicas, one PostgreSQL instance, one SeaweedFS instance, and warm workers for sentiment and MiniLM. Both gateways returned the expected sentiment labels and 384-dimensional normalized embeddings. The semantic smoke pair scored 0.877 cosine similarity, compared with −0.039 for the unrelated sentence in the same check.

| Exercise | Observed result |
| --- | --- |
| Immutable registration and deployment replay | The identical MiniLM upload returned the existing version. A conflicting archive was rejected. Repeating deploy retained generation 1. |
| Controller restart | The independent operator recorded embedding generation 2 while the controller was down. The replacement controller processed generation 2 and brought both replicas to readiness. |
| Live pod replacement | Kubernetes replaced both sentiment pods. The two gateways discovered their replacements through EndpointSlices. All 120 sampled predictions returned HTTP 200, and both stable route revisions stayed fixed. |
| Invalid artifact and retirement | The correctly hashed but invalid ONNX release reached a failed condition with zero ready replicas. Activation was rejected. Its idle deployment then retired to zero replicas. The stable release was protected. |
| PostgreSQL outage | The deploy command reported the database was unavailable. Four direct prediction checks covering both models and both gateways succeeded. |
| Discovery authorization outage | Both gateways initially served from cached routes. They returned unready while remaining live after 20.11 seconds from removing access. Both resumed serving after the binding was restored. |
| Restore to a disposable database | The backup restored two models, three versions, and the two stable revisions. The restore verified the stored embedding digest and reconciled both active versions to two ready workers and the retired version to zero. |

Two follow-up sentiment calls reached the 400 ms prediction deadline after the restore test. One ended an initial spot check. The subsequent 16-call spot check served 15 requests successfully across both models and gateways. The timed-out follow-up call recorded HTTP 504 at 406 ms client-side. The [follow-up measurements](post-restore-spot-checks.json) are independent of the 120-request rollout sample.

This is a functional and recovery sample on Kubernetes v1.35.8 with loopback clients. The 120-request rollout probe counts HTTP outcomes, and its offered load was chosen to test membership changes. It is separate from the Stage 5 throughput matrix and from Stage 7 autoscaling measurements.

[End-to-end results](lifecycle.json) · [Restore results](restore.json) · [Image and bundle provenance](provenance.json) · [Archived cluster and gateway evidence](raw-evidence.tar.gz) · [Archive checksum](raw-evidence.tar.gz.sha256)

The database dump, reproducible model archives, generated lab credentials, and checksummed ARM64 image exports are retained under `.relay/` on SSK. The raw evidence archive contains synthetic request IDs, gateway telemetry, and Kubernetes resource summaries. The [kind runbook](../../deploy/stage6/README.md) provides the reproduction steps.
