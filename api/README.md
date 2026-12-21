# Prediction contract

[OpenAPI 3.1](openapi.json) describes the first private lab endpoint, `POST /v1/models/{model}/predict`. The first adapter is named `sentiment`. The gateway chooses and pins a concrete version for each request. Clients learn the version from the response.

The Stage 3 baseline uses a `400 ms` server deadline. `X-Relay-Timeout-Ms` can shorten it. A separate `250 ms` per-request budget defines timely predictions. A valid response received between those values can count as successful and miss the timely budget. A caller disconnect may prevent an HTTP response. Keep that outcome observable separately.

The gateway checks body bytes before parsing. The public schema counts Unicode code points after parsing. Whitespace-only input and unexpected keys are invalid. The worker applies token limits after validation, accepts deterministic right truncation, and records the truncation flag internally. Confidence is the model's normalized score and has no calibration claim.

`429` means admission or an applicable quota refused work. `503` means serving capacity cannot accept or finish the request. `504` means Relay's effective deadline expired. A worker connection failure can lead to either `503` or `504`, depending on whether the deadline has expired. The response contains a safe message and request ID for correlation.

The reference deployment binds to loopback. Set the gateway's `--api-token-file` to require a bearer token for predictions. Missing or invalid credentials then return `401` with a Bearer challenge.

## Kubernetes embeddings

`POST /v1/models/embedding/predict` takes the same JSON text input as sentiment. The response identifies the served embedding release and returns `prediction.dimensions` and `prediction.embedding`. The vector has 384 components and unit L2 norm, so dot products between the returned vectors give cosine similarity. The embedding MiniLM adapter uses masked mean pooling and the worker's existing fixed 128-token input policy. See the [Kubernetes serving guide](../deploy/stage6/README.md).

Kubernetes gateways expose the assigned release and revision in response headers after route selection. The response body identifies the verified served release on success. During a canary, assignment is pinned across queueing and retries. [Rollout controls](../deploy/stage8/README.md)
