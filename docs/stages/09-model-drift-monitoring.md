# Stage 09 — Monitor drift and make alerts actionable

[Previous — Canary rollouts and rollback](08-canary-rollouts-and-rollback.md) · [Next — Benchmarks and showcase](10-benchmarks-cost-and-showcase.md)

**Outcome.** Relay shows whether the inputs seen by a serving model differ materially from a pinned reference. The system can distinguish a stable window, a credible shift and an undersampled or unhealthy window. Serving continues while the drift pipeline is delayed or unavailable.

## Pick a population and useful summaries

Start with a clear hypothesis. Product feedback was usually short, then longer support narratives entered the same pipeline. A larger share of inputs may now hit the tokenizer limit. That changes how much information the model sees. It creates a specific signal an operator can investigate.

For the initial sentiment run, collect only approved summaries:

| Feature | Measurement point | Possible explanation for a shift |
| --- | --- | --- |
| Input length bins | Before or during length-limited preprocessing, using an explicitly documented measure. | Changes in feedback source or format. |
| Truncation rate | Worker adapter records whether the input exceeded the tokenizer window. | More requests lose information at the model input boundary. |
| Prediction mix | Gateway records the final response's approved label category. | Different input mix, model behavior or routing. Inspect alongside version and corpus changes. |
| Coverage | Compare aggregated sample counts against successful eligible predictions and inspect rejection rates. | Missing telemetry, a full collector, or overload filtering which calls finish. |

Count a completed valid logical prediction once from its final gateway outcome. Summaries returned from an internal worker attempt can be used when building the approved event, while retry attempts and warmup traffic are excluded. This first drift population is completed requests, so report how much offered traffic was rejected or never finished. If that gap grows, flag the window as potentially biased. Keep raw feedback, tokens, full output vectors and user IDs out of monitoring storage.

## Create a versioned reference and window job

1. **Freeze the reference.** Build it from a licensed, representative input fixture or a reviewed healthy serving period. Store model version, tokenizer and feature-schema revisions, population rules, fixed bin edges including overflow, reference count, and the input-corpus or aggregate digest. For a new model or feature schema, validate whether the previous reference is comparable before reusing it.
2. **Collect asynchronously.** Have the gateway place approved, sampled feature events in a bounded buffer and aggregate per model version and fixed time window. A slow collector must never hold up inference. Track drops and sampling coverage. Use UTC window boundaries and a deterministic sampling rule so replays and paired tests can be compared.
3. **Persist with a clear retry model.** For the first version, keep one aggregate record per gateway instance, time window and feature, keyed by a stable identity. Upsert snapshots idempotently and combine compatible bins. Give each result the window and reference ID used to compute it. Define a small grace interval for late data and an explicit policy for results after that interval. Configure retention limits and restart behavior. Local buffered samples lost during a restart count against coverage.
4. **Score a completed window.** Normalize current and reference bin counts, handle zero-mass terms consistently, and calculate Jensen–Shannon divergence with base-2 logarithms. Label the reported quantity and use a threshold calibrated for that exact quantity. If using an implementation that returns Jensen–Shannon distance, square it before comparing a divergence threshold or calibrate explicitly for distance. [SciPy Jensen–Shannon distance definition](https://docs.scipy.org/doc/scipy/reference/generated/scipy.spatial.distance.jensenshannon.html)
5. **Apply evidence gates.** Require both a minimum sample count and usable telemetry coverage. Calibrate thresholds from replayed normal windows, including ordinary variation. Require a sustained exceedance across a defined number of windows before alerting. Track whether calibration is per feature, which features can trigger an alert, and how many comparisons the policy makes. Mark low or missing samples explicitly. Do not replace a baseline automatically after a shift.

For two fixed histograms `P` and `Q`, the shared mixture `M` is their elementwise average. Divergence is half the KL divergence from `P` to `M` plus half from `Q` to `M`. Use common bin edges and a consistent empty-bin convention across runs. Record the histogram definitions so investigators can see which categories or lengths moved.

## Show the operator what to investigate

The dashboard should show the score, threshold, reference identity, sample count, coverage, time range, and side-by-side histograms for the triggering feature. A useful alert identifies the first sustained crossing, the affected model version, and whether the truncation rate or input lengths explain it. Give it a deduplication key and recovery condition so one shift does not emit an alert every window.

An operator can check a tokenizer or schema release, changes to input sources, windows with high rejection rates, or collection lag. Record any decision to rebaseline or collect labels. If delayed ground truth exists, measure quality with its own sample definition, class mix and version. Distribution shift is evidence about a population. Accuracy or concept change requires supporting outcome evidence. [Evidently data drift guide](https://www.evidentlyai.com/ml-in-production/data-drift)

## Run the drift drills

| Replay | Expected evidence |
| --- | --- |
| Stable input distribution with natural variation | Score and sample counts stay visible. Report observed false alerts over repeated windows. |
| Inject more long text at a known timestamp | Input length and truncation move. Record the first window affected, the time to alert and the feature that triggered it. |
| Too few observations | Window is insufficient data and contributes no promotion or rollback signal. |
| Collector pause or restart | Serving throughput and latency remain within their tested baseline variability. Capture lost samples, gaps and warning state. |
| Two versions with different tokenizers or output schemas | Observations and references remain scoped to their version and feature revision. |
| Replay an aggregate after a retry | The record is updated or deduplicated according to the stored window identity. Alert history does not multiply for the same event. |

## Implemented and verified

The gateway emits bounded sentiment aggregates over its private telemetry listener. A separate SQLite observer seals UTC windows and applies per-version divergence, coverage, and sustained-crossing gates. The Drift console shows both histograms, sample coverage and alert history, including historical windows.

In a two-gateway live replay, long feedback shifted the truncation rate from **0% to 100%**. The alert fired after **44.011 seconds**, then recovered after two ordinary windows. Three normal windows emitted zero alerts. The sparse window was marked insufficient. All 72 predictions in the missing-source drill completed successfully, while the drift observer marked that window unhealthy. A separate seeded test observed zero false alerts across 120 synthetic normal windows. Distribution shift does not establish a change in model accuracy.

[Operator guide](../../deploy/stage9/README.md) · [Replay and audit](../../benchmarks/stage9/README.md)

## Verified before advancing

- [x] Drift data contains only approved summaries and did not add an unbounded or blocking path to inference.
- [x] Threshold, sample size, coverage and persistence behavior can be checked from the stored reference and window results.
- [x] Stable, shifted, and undersampled replay results are reproducible. Evidence includes detection delay and observed false alerts.
- [x] The operator can explain one detected shift and the next investigation. Any claim about prediction quality has separate label-based evidence.

**Keep.** Reference manifest, calibration runs, feature schema, aggregate/window records, alert example and a drift runbook. Stage 10 incorporates the replay in the final demonstration.
