# Local inference console

The TypeScript frontend compiles to a single ES module. Browser-native fetch, SVG and HTML tables cover these views without a runtime framework. A Python standard-library adapter binds to loopback and serves a fixed set of assets and upstream queries. It runs outside the serving path. [Startup and demo](../docs/demo.md)

| Method and resource | Result |
|---|---|
| GET `/api/trials` | Frozen trial rows with experiment, profile, replica condition, offered rate, valid/s, timely/s, percent valid, latency percentiles, and available batch and memory observations. |
| GET `/api/final-study` | Recomputed repeat summaries, empirical reliability and two modeled cost bases from the final study. |
| GET `/api/scaling` | Archived fixed and dynamic arms with matched traffic phases, ready-replica seconds, CPU and memory. |
| GET `/api/live` | An evaluation timestamp, five-minute throughput history as timestamp/value pairs, and instant samples with named series, original Prometheus labels and nullable numeric values. |
| GET `/api/models` | Immutable model/version, digest, precision, schema, runtime profile, stable flag and observed readiness from the local registry. Includes registered releases without a deployment. |
| GET `/api/events` | Up to twelve recent namespace events ordered by time, with reason and object name. Kubernetes events expire. |
| POST `/api/predict/{model}` | Same JSON body, status and response as the gateway for sentiment or embedding. Client specifies the adapter, gateway pins the serving version at ingress. |

Live observation endpoints cache responses for five seconds. Navigating away aborts the browser request. Errors are visible and live views poll again after five seconds. Non-finite Prometheus values serialize as null. Every live statistic is measured, and model assignments are taken from the worker's scrape labels. A missing worker scrape can hide a process. Gateway queues are shared by compatible version and cannot be attributed to an individual worker before reservation.

Browser code receives neither cluster credentials nor an arbitrary proxy. Upstream hosts, query expressions, SQL, namespace and command arguments are fixed. The server accepts local Host and Origin values and restricts prediction size and concurrent upstream operations. The caller is a trusted local developer with existing Kubernetes rights. The only browser write is an ordinary inference call. Model deployment, scaling, load and fault injection stay in explicit CLI workflows.


## Final study

Open **Benchmark lab → Final study** to inspect half a dozen full-trace measurements and the four failure drills. The report loads from the local Git snapshot and works with Docker stopped. Whole-node price and worker allocation are two independent models. A sampled health probe and a correctly served prediction answer different questions. [Final results and raw evidence](../benchmarks/stage10/README.md)
