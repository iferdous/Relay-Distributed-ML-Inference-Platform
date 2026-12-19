# Replica routing and worker recovery

Stage 5 runs one gateway and two CPU workers with private gRPC endpoints. Each worker advertises a process ID, warmup state, model, version, schema revision, input width, slot count and maximum items per batch. The process ID changes on restart. A reservation holds one local RPC slot and counts its items until the RPC returns. A late completion releases only the process that received the original reservation.

```mermaid
flowchart LR
    Caller --> Gateway["Go gateway and bounded batch scheduler"]
    Gateway --> Pool["Replica eligibility and reservation"]
    Pool --> A["Worker A · ONNX"]
    Pool --> B["Worker B · ONNX"]
    Pool -. Describe .-> A
    Pool -. Describe .-> B
```

| Policy | Selection |
| --- | --- |
| `round-robin` | Walk configured replicas from a rotating cursor and reserve the first eligible slot. |
| `least-outstanding` | Minimize reserved items across eligible replicas. Walk from the rotating cursor to break ties. |

Eligibility requires a recent ready observation and an exact match for model, version, schema revision and shape. A selected batch must fit the advertised per-RPC item cap. The gateway probes each configured process every 150 ms with a 100 ms probe deadline. It rejects observations older than 600 ms. Each process enforces its own inference cap, including work whose caller has timed out. Reservations describe one gateway's view of capacity.

The scheduler owns the primary bounded queue. When compatible replicas are full after scheduler admission, the router waits at most 25 ms inside the original queue expiry and RPC deadline. An unavailable pool returns HTTP 503. Capacity pressure returns HTTP 429. An exhausted request deadline returns HTTP 504. Gateway readiness requires a compatible ready replica, while liveness checks only the gateway process.

## How retries and drain work

An inference RPC returning gRPC `Unavailable` can trigger one application retry on a different eligible replica for the same contract. The alternate uses the original item IDs and stays within the original deadline. Canceled items and items with less than 80 ms left are skipped. The shared budget starts with two retry credits, earns one tenth of a retry per first attempt, and caps stored credit at two retries. Admission rejections, invalid inputs, malformed replies and expired deadlines are terminal. A retry can duplicate worker computation when delivery of the first result failed.

Two consecutive unavailable results can quarantine a process for at least one second. A successful readiness probe after cooldown reopens it. Set the threshold and cooldown with `--routing-quarantine-failures` and `--routing-quarantine-cooldown`. A new process starts with fresh reservations and health. The pool keeps at most 32 configured endpoints and closes its probes and gRPC channels on gateway shutdown. Stage 6 will supply live endpoints from Kubernetes.

On SIGTERM, the worker enters draining state, closes admission, reports draining for the lab's 350 ms notice, then allows active RPCs up to five seconds to finish. The Compose stop budget is ten seconds. The caller deadline still controls what the client can receive.

## Run the Compose lab

Provision the pinned model with the [worker guide](../worker/README.md), then run these commands from the checkout. The API listens on `127.0.0.1:18080`, gateway metrics on `19090`, and worker metrics on `19091` and `19092`. The workers' gRPC ports stay inside Compose.

```sh
docker compose -f compose.stage5.yaml build worker-a gateway
docker compose -f compose.stage5.yaml up -d --no-build --pull never --wait
python3 scripts/stage3_smoke.py http://127.0.0.1:18080
```

Pass `RELAY_ROUTING_POLICY=round-robin` to select round robin. The local lab invocation enables configurable worker B delay through a read-only harness script. Run the benchmark and incident drills separately to avoid changing host contention during trials.

```sh
python3 scripts/run_stage5_benchmark.py .relay/stage5-replay
python3 scripts/audit_stage5_benchmark.py .relay/stage5-replay .relay/stage5-audit
python3 scripts/stage5_faults.py .relay/stage5-drills
docker compose -f compose.stage5.yaml down
```

Compare the outcome counters with `relay_route_attempts_total`, `relay_route_items_total`, `relay_route_rpc_duration_seconds`, `relay_route_retry_decisions_total`, and `relay_route_worker_reserved_items`. Read the worker-state metric alongside the gateway readiness check. Labels contain configured endpoint names, bounded outcomes and attempt numbers. The drill's optional structured logs correlate reservation times, process IDs and request IDs without exporting prediction inputs.

[Stage 5 walkthrough](../docs/stages/05-load-balancing-and-recovery.md) · [Benchmark workload](../benchmarks/README.md)
