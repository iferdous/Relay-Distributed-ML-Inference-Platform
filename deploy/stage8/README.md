# Operate a versioned canary

Both gateway readers, the registry controller and the operator CLI must support weighted snapshots before opening a rollout. Start with the [Stage 6 lab](../stage6/README.md), a warm stable release, and the same local kubeconfig. The upgrade keeps the existing worker templates and HPA ownership. Run `bash scripts/stage8_up.sh` from the checkout. The controller applies migration 003 at startup.

## Change traffic

A trusted operator can use the following Bash function in the dedicated lab. The CLI's JSON result contains the next `Revision`. Supply that exact number as `--expected` on the next command. Keep the original parameters, operation ID and observation file if a reply is lost. Replay returns the original receipt. Reusing the ID with a different request fails.

```bash
export KUBECONFIG="$PWD/.relay/stage6/kubeconfig"
ctl() { kubectl --context kind-relay-stage6 -n relay-stage6 exec -i deploy/relay-operator -- /relayctl "$@"; }
ctl routes
ctl register --model embedding --version v3 < .relay/stage6/embedding.tar
ctl deploy --model embedding --version v3 --replicas 2 --actor release-engineer
ctl wait --model embedding --version v3
ctl rollout --model embedding --action prepare --version v3 --operation my-release-prepare --expected "$stable_revision"
```

Prepare checks the model, schema revision and tensor width. It leaves candidate traffic at zero. Run private golden predictions against both release Services first. The [live harness](../../scripts/stage8_live.py) checks the gRPC contract, response release, dimensions, normalization and each component of the candidate output against the control. `--golden-verified` is an operator attestation. Reserve enough warm stable capacity for a full rollback.

```bash
ctl rollout --model embedding --action observe --version v3 --operation my-release-observe \
  --expected "$prepared_revision" --weight-bps 2500 --golden-verified
ctl rollout --model embedding --action decide --operation my-release-decide \
  --expected "$observing_revision" < observations.json
ctl rollout-history --model embedding
```

A weight of 2500 assigns 25% of eligible request IDs to the candidate in expectation. The stable share is the complement to 10,000 basis points. Full promotion changes the stable pointer atomically. Assignment happens once before enqueue. The gateway returns `X-Relay-Assigned-Version` and `X-Relay-Route-Revision` once a route resolves, including on downstream errors. A successful body's `version` confirms which worker release served it. Queued and in-flight items retain their original key and deadline. When rollback removes the candidate endpoints, queued dispatches without an eligible worker can return 503. Already reserved calls may finish. No cross-version retry occurs.

## Decision policy

The authorized observer supplies JSON samples containing `ID`, `Gateway`, `Revision`, `Assigned`, `Served`, HTTP `Status`, a golden-output `Correct` flag, client `Millis` and UTC completion time `At`. This is trusted client evidence. Preserve the complete window including errors. The registry does not attest the client identity or independently collect these measurements.

| Decision | Conditions |
|---|---|
| Promote | Current observation revision, two distinct gateway sources with samples in the last 10 s, ≥30 s observation, ≥60 stable and ≥20 candidate samples, ≥99% correct HTTP 200 per arm, both p95 ≤250 ms and candidate p95 ≤stable p95 +100 ms. Both pools must still be warm. |
| Emergency rollback | ≥5 candidate samples, ≥80% unsuccessful, with ≥10 stable samples, stable ≥99% correct and stable p95 ≤250 ms. |
| Hold at zero candidate weight | Missing or sparse evidence, unhealthy stable control or promotion-time capacity loss. The reconciler expires an abandoned observation after ten minutes. Reopen a held release with a new observe operation. |
| Ordinary rollback | A sufficiently sampled candidate misses its gate while stable passes, or the operator explicitly requests rollback. |

The control plane records every accepted command and result in one PostgreSQL transaction under the model lock. Rejected stale revisions cannot overwrite a newer decision. Kubernetes route publication and gateway discovery follow asynchronously. Two-minute retention protects both versions against retirement after promotion or rollback. `finish` releases rollout ownership after that window. Stable remains protected by the registry. The operator can then retire an idle release explicitly.

## Confirm rollback at the serving boundary

```bash
ctl rollout --model embedding --action rollback --operation my-release-revert --expected "$current_revision"
ctl routes
ctl rollout-history --model embedding
```

Check `relay_route_revision{model="embedding"}` **per gateway** and send predictions directly to each ready gateway. Require the new revision, original version and correct output from each. A registry receipt alone confirms only the durable traffic intent. The harness times from just before launching the operator command to the first qualifying response completed on each gateway.

A gateway stops selecting the canary six seconds after its last successful route read and can continue serving cached stable for the remainder of its discovery lease. EndpointSlice events cannot extend candidate authorization. The optional lab Prometheus raises `RelayRouteLeaseExpired` for a stale reader and `RelayRouteRevisionDiverged` for a persistent split. Evaluate `relay_canary_route_fresh == 0` to identify stale readers and compare route revisions across instances. Discovery expires completely after 20 s. After promotion, an isolated gateway can still call its cached promoted release “stable.” Remove it using a Service-only selector, confirm EndpointSlice removal, and verify healthy traffic on the survivor. Preserve the gateway role label used by the worker NetworkPolicy. Kubernetes updates EndpointSlices from the Service selector. [Kubernetes EndpointSlices](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/) Rejoin only after the isolated gateway directly confirms the rollback revision. The [isolation drill](../../scripts/stage8_isolation.py) exercises this procedure with a separate service account so the second gateway retains API access.

## Reproduce the live measurements

Use a fresh embedding lab with `embedding/v1` warm and the archive in `.relay/stage6/embedding.tar`. The Python environment needs the repo's [pinned gRPC dependencies](../../proto/requirements.txt). Each output directory must be new. Commands are scoped to Relay's dedicated kind namespace.

```sh
PYTHONPATH=. python scripts/stage8_live.py healthy .relay/stage8/my-healthy
python scripts/stage8_finish.py
PYTHONPATH=. python scripts/stage8_live.py fault .relay/stage8/my-fault
python scripts/stage8_finish.py
PYTHONPATH=. python scripts/stage8_isolation.py .relay/stage8/my-isolation
python scripts/stage8_finish.py
python scripts/audit_stage8.py .relay/stage8/my-fault
```

The fault test temporarily withdraws only the candidate's Service endpoints and restores its selector in a cleanup block. The isolation drill temporarily replaces one gateway with an individually revocable lab pod and restores the original deployment. If a run stops midway, inspect `rollout-history`, the stable pointer, both gateway revisions and ready endpoints before resuming. A held release can retry the healthy drill with `--resume-held`. Use a fresh operation ID to roll back an observing or promoted release.
