type View =
  | "Overview"
  | "Models"
  | "Drift"
  | "Workers"
  | "Playground"
  | "Benchmark lab"
  | "System visualizer";
type Trial = {
  group: string;
  profile: string;
  condition: string;
  workers: number;
  cap: number;
  offered: number;
  trial: string;
  success: number;
  goodput: number;
  valid: number;
  p50: number;
  p95: number;
  p99: number;
  batch: number | null;
  rss_mib: number | null;
};
type Sample = { labels: Record<string, string>; value: number | null };
type Live = {
  at: number;
  history: [number, number | null][];
  samples: Sample[];
};
type Model = {
  model: string;
  version: string;
  digest: string;
  profile: Record<string, unknown>;
  schema_revision: number;
  precision: string;
  source: string;
  condition: string;
  ready: number | null;
  desired_replicas: number | null;
  stable: boolean;
};
type EventRow = { time: string; reason: string; object: string };
type Point = [number, number];
type Line = { name: string; points: Point[] };
const views: View[] = [
  "Overview",
  "Models",
  "Drift",
  "Workers",
  "Playground",
  "Benchmark lab",
  "System visualizer",
];
const descriptions: Record<View, string> = {
  Drift: "Compare completed sentiment predictions with a pinned reference.",
  Overview: "Gateway outcomes and worker capacity over the last minute.",
  Models:
    "Registered releases, artifact identity and observed deployment state.",
  Workers:
    "Per-process execution, readiness and resource consumption from Prometheus.",
  Playground: "Submit text and inspect the release selected by the gateway.",
  "Benchmark lab":
    "Compare measured trials from the same workload and serving topology.",
  "System visualizer":
    "Step through one compatible batch from arrival to delivery.",
};
const view = document.querySelector<HTMLElement>("#view")!;
const slug = (s: string) => s.toLowerCase().replaceAll(" ", "-");
const esc = (x: unknown) =>
  String(x ?? "—").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ]!,
  );
const fmt = (x: number | null | undefined, d = 1) =>
  x == null || !Number.isFinite(x) ? "—" : x.toFixed(d);
const box = (title: string, body: string) =>
  `<section><h2>${esc(title)}</h2>${body}</section>`;
const metric = (label: string, value: string, unit = "") =>
  `<div class="metric"><span>${esc(label)}</span><strong>${esc(value)}</strong><em>${esc(unit)}</em></div>`;
const table = (headers: string[], rows: unknown[][]) =>
  rows.length
    ? `<table><thead><tr>${headers.map((v) => `<th scope="col">${esc(v)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`
    : "<p>No observations in this window.</p>";
const select = (
  label: string,
  id: string,
  values: string[],
  selected: string,
) =>
  `<label>${esc(label)}<select id="${id}">${values.map((v) => `<option ${v === selected ? "selected" : ""}>${esc(v)}</option>`).join("")}</select></label>`;
const field = (id: string) =>
  document.querySelector<HTMLSelectElement>("#" + id)!;
let controller = new AbortController();
let timer: ReturnType<typeof setTimeout>;
async function api<T>(
  path: string,
  signal: AbortSignal,
  body?: string,
): Promise<T> {
  const response = await fetch(path, {
    signal,
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : {},
    body,
  });
  const result = await response.json();
  if (!response.ok)
    throw Error(
      typeof result.error === "string" ? result.error : JSON.stringify(result),
    );
  return result as T;
}
function chart(lines: Line[], xlabel: string, ylabel: string) {
  const all = lines.flatMap((l) => l.points);
  if (!all.length) return "<p>No samples available.</p>";
  const left = 65,
    right = 860,
    top = 22,
    bottom = 185;
  const min = Math.min(...all.map((p) => p[0])),
    max = Math.max(...all.map((p) => p[0]));
  const ceiling = Math.max(1, ...all.map((p) => p[1])) * 1.08;
  const x = (v: number) =>
    left + ((v - min) / (max - min || 1)) * (right - left);
  const y = (v: number) => bottom - (v / ceiling) * (bottom - top);
  const colors = ["#9caeff", "#58cbb4", "#efa774", "#cba0e7"];
  const grid = [0, 0.25, 0.5, 0.75, 1]
    .map(
      (t) =>
        `<path d="M${left} ${y(t * ceiling)}H${right}" stroke="#303844"/><text x="50" y="${y(t * ceiling) + 4}" text-anchor="end">${fmt(t * ceiling)}</text>`,
    )
    .join("");
  const ticks = [...new Set(all.map((p) => p[0]))].sort((a, b) => a - b);
  const labels = ticks.filter(
    (_, i) =>
      ticks.length < 10 ||
      i % Math.ceil(ticks.length / 7) === 0 ||
      i === ticks.length - 1,
  );
  const drawing = lines
    .map(
      (l, i) =>
        `<polyline fill="none" stroke="${colors[i % 4]}" stroke-width="2.7" points="${l.points.map((p) => x(p[0]) + "," + y(p[1])).join(" ")}"/>${l.points.map((p) => `<circle cx="${x(p[0])}" cy="${y(p[1])}" r="3" fill="${colors[i % 4]}"><title>${esc(l.name)} · ${p[0]} / ${fmt(p[1])}</title></circle>`).join("")}`,
    )
    .join("");
  return `<svg class="chart" viewBox="0 0 900 235" role="img" aria-label="${esc(ylabel)} by ${esc(xlabel)}"><g fill="#aab5c6" font-size="12" font-family="system-ui"><text x="10" y="13">${esc(ylabel)}</text>${grid}${labels.map((v) => `<text x="${x(v)}" y="205" text-anchor="middle">${v}</text>`).join("")}<text x="460" y="230" text-anchor="middle">${esc(xlabel)}</text></g>${drawing}</svg><div class="legend">${lines.map((l, i) => `<span><i style="background:${colors[i % 4]}"></i>${esc(l.name)}</span>`).join("")}</div>`;
}
type ScalingPhase = {
  start_s: number;
  offered_rps: number;
  goodput_per_s: number;
  max_sampled_ready: number;
  p95_ms: number;
};
type ScalingArm = {
  issued: number;
  valid: number;
  timely: number;
  ready_replica_seconds: number;
  approx_worker_cpu_seconds: number;
  peak_worker_rss_mib: number;
  p95_ms: number;
  phases: Record<string, ScalingPhase>;
};
type Scaling = Record<"fixed" | "dynamic", ScalingArm>;
function scalingComparison(data: Scaling) {
  const arms = ["fixed", "dynamic"] as const;
  const curves = arms.map((name) => ({
    name,
    points: Object.values(data[name].phases).map(
      (p) => [p.start_s, p.goodput_per_s] as Point,
    ),
  }));
  const phases = Object.entries(data.dynamic.phases);
  return (
    box(
      "Timely throughput by workload phase",
      chart(curves, "Phase start (seconds)", "Timely predictions / s") +
        "<p>Points are phase means. Both arms missed the 24 RPS peak target.</p>",
    ) +
    box(
      "Full-trace resource comparison",
      table(
        [
          "Capacity policy",
          "Issued",
          "Valid",
          "Timely",
          "p95 ms",
          "Ready-replica s",
          "Worker CPU s",
          "Peak RSS MiB",
        ],
        arms.map((name) => {
          const a = data[name];
          return [
            name,
            a.issued,
            a.valid,
            a.timely,
            a.p95_ms,
            fmt(a.ready_replica_seconds),
            fmt(a.approx_worker_cpu_seconds),
            fmt(a.peak_worker_rss_mib),
          ];
        }),
      ),
    ) +
    box(
      "Phase measurements",
      table(
        [
          "Phase",
          "Offered/s",
          "Fixed timely/s",
          "HPA timely/s",
          "HPA max ready",
          "HPA p95 ms",
        ],
        phases.map(([name, p]) => [
          name,
          p.offered_rps,
          fmt(data.fixed.phases[name].goodput_per_s),
          fmt(p.goodput_per_s),
          p.max_sampled_ready,
          p.p95_ms,
        ]),
      ),
    )
  );
}
type FinalCapacity = Record<
  string,
  { median: number; min: number; max: number }
>;
type FinalTrial = {
  goodput_per_s: number;
  valid_rate: number;
  p95_ms: number;
  whole_node_usd_per_million: number | null;
  allocated_workers_usd_per_million: number | null;
};
type FinalPhase = {
  start_s: number;
  goodput_per_s: number;
  offered_rps: number;
};
type FinalArm = { trial: FinalTrial; phases: Record<string, FinalPhase> };
type FinalProbe = { ok: number; n: number };
type FinalIncident = {
  issued: number;
  valid: number;
  timely: number;
  p95_ms: number;
  sampled_recovery_s: number | null;
  probe: Record<"ready" | "live", FinalProbe>;
};
type FinalStudy = {
  capacity: Record<"fixed" | "dynamic", FinalCapacity>;
  pairs: { number: number; arms: Record<"fixed" | "dynamic", FinalArm> }[];
  reliability: Record<string, FinalIncident>;
};
function finalStudy(study: FinalStudy) {
  const arms = ["fixed", "dynamic"] as const;
  const labels = { fixed: "Fixed four", dynamic: "HPA one to four" };
  const center = (values: number[]) =>
    [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
  const series = arms.map((k) => ({
    name: labels[k],
    points: Object.entries(study.pairs[0].arms[k].phases).map(
      ([name, p]) =>
        [
          p.start_s,
          center(
            study.pairs.map((pair) => pair.arms[k].phases[name].goodput_per_s),
          ),
        ] as Point,
    ),
  }));
  return (
    "<p>Matched local traces. Plotted values are medians across " +
    study.pairs.length +
    " pairs.</p>" +
    box(
      "Timely predictions across the trace",
      chart(series, "Phase start (seconds)", "Timely predictions / s"),
    ) +
    box(
      "Serving and modeled cost",
      table(
        [
          "Policy",
          "Timely/s",
          "Valid",
          "Client p95",
          "Ready-replica s",
          "Whole-node USD / million",
          "Worker-only USD / million",
        ],
        arms.map((k) => {
          const a = study.capacity[k];
          return [
            labels[k],
            fmt(a.goodput_per_s.median, 2),
            fmt(100 * a.valid_rate.median, 2) + "%",
            fmt(a.p95_ms.median, 0) + " ms",
            fmt(a.ready_replica_seconds.median),
            "$" + fmt(a.whole_node_usd_per_million?.median, 2),
            "$" + fmt(a.allocated_workers_usd_per_million?.median, 2),
          ];
        }),
      ) +
        "<p>Per million timely predictions. Whole-node and worker-only figures use separate public-rate assumptions.</p>",
    ) +
    box(
      "All paired outcomes",
      table(
        ["Pair", "Policy", "Goodput", "Valid", "p95 ms"],
        study.pairs.flatMap((p) =>
          arms.map((k) => {
            const t = p.arms[k].trial;
            return [
              p.number,
              labels[k],
              fmt(t.goodput_per_s, 2),
              fmt(t.valid_rate * 100, 2) + "%",
              t.p95_ms,
            ];
          }),
        ),
      ),
    ) +
    box(
      "Observed reachability and recovery",
      table(
        [
          "Drill",
          "Valid / issued",
          "Timely",
          "Health probes",
          "Readiness probes",
          "Recovery confirmed",
        ],
        Object.entries(study.reliability).map(([name, r]) => [
          name.replaceAll("_", " "),
          r.valid + "/" + r.issued,
          r.timely,
          r.probe.live.ok + "/" + r.probe.live.n,
          r.probe.ready.ok + "/" + r.probe.ready.n,
          r.sampled_recovery_s == null
            ? "—"
            : fmt(r.sampled_recovery_s, 2) + " s",
        ]),
      ),
    )
  );
}
function benchmark(
  rows: Trial[],
  scaling: Scaling,
  final: FinalStudy | null,
  body: HTMLElement,
) {
  let group = "Batch comparison",
    rate = "All",
    condition = "uniform",
    measure: keyof Trial = "goodput";
  const metrics = {
    goodput: "Timely predictions / s",
    success: "Valid predictions / s",
    p95: "Client p95 (ms)",
    p99: "Client p99 (ms)",
  };
  function render() {
    const experiment = select(
      "Experiment",
      "group",
      [
        ...new Set(rows.map((r) => r.group)),
        "Autoscaling",
        ...(final ? ["Final study"] : []),
      ],
      group,
    );
    const bindExperiment = () => {
      field("group").onchange = () => {
        group = field("group").value;
        render();
      };
    };
    if (group === "Final study" && final) {
      body.innerHTML =
        '<div class="filters">' + experiment + "</div>" + finalStudy(final);
      bindExperiment();
      return;
    }
    if (group === "Autoscaling") {
      body.innerHTML =
        '<div class="filters">' +
        experiment +
        "</div>" +
        scalingComparison(scaling);
      bindExperiment();
      return;
    }
    const cohort = rows.filter((r) => r.group === group);
    const conditions = [...new Set(cohort.map((r) => r.condition))];
    if (!conditions.includes(condition)) condition = conditions[0];
    const candidates = cohort.filter((r) => r.condition === condition);
    const rates = [...new Set(candidates.map((r) => r.offered))]
      .sort((a, b) => a - b)
      .map(String);
    if (!rates.includes(rate)) rate = "All";
    const chosen = candidates.filter(
      (r) => rate === "All" || String(r.offered) === rate,
    );
    const lines = [...new Set(chosen.map((r) => r.profile))].map((name) => {
      const same = chosen.filter((r) => r.profile === name);
      const points = [...new Set(same.map((r) => r.offered))]
        .sort((a, b) => a - b)
        .map((v) => {
          const reps = same.filter((r) => r.offered === v);
          return [
            v,
            reps.reduce((sum, r) => sum + Number(r[measure]), 0) / reps.length,
          ] as Point;
        });
      return { name, points };
    });
    body.innerHTML = `<div class="filters">${experiment}${select("Replica condition", "condition", conditions, condition)}${select("Offered RPS", "rate", ["All", ...rates], rate)}${select("Measure", "measure", Object.values(metrics), metrics[measure as keyof typeof metrics])}</div><div class="grid">${metric("Measured trials", String(chosen.length))}${metric("Workers", String(chosen[0]?.workers ?? "—"))}${metric("Offered load", rate === "All" ? rates[0] + "–" + rates.at(-1) : rate, "req/s")}${metric("Timely objective", "250", "ms")}</div>${box(String(metrics[measure as keyof typeof metrics]), chart(lines, "Offered requests / s", metrics[measure as keyof typeof metrics]) + "<p>Points show the mean across repeats. Individual measurements appear below.</p>")}${box(
      "Trial measurements",
      table(
        [
          "Profile",
          "Condition",
          "Cap",
          "Load/s",
          "Valid/s",
          "Timely/s",
          "Errors %",
          "p50 ms",
          "p95 ms",
          "p99 ms",
          "Mean batch",
          "Peak MiB",
        ],
        chosen.map((r) => [
          r.profile,
          r.condition,
          r.cap,
          r.offered,
          fmt(r.success),
          fmt(r.goodput),
          fmt(100 - r.valid),
          r.p50,
          r.p95,
          r.p99,
          fmt(r.batch, 2),
          fmt(r.rss_mib, 0),
        ]),
      ),
    )}`;
    bindExperiment();
    field("condition").onchange = () => {
      condition = field("condition").value;
      render();
    };
    field("rate").onchange = () => {
      rate = field("rate").value;
      render();
    };
    field("measure").onchange = () => {
      measure = (Object.keys(metrics) as (keyof typeof metrics)[]).find(
        (k) => metrics[k] === field("measure").value,
      )!;
      render();
    };
  }
  render();
}
function playground(body: HTMLElement, signal: AbortSignal) {
  body.innerHTML =
    box(
      "Prediction request",
      `<form><div class="filters">${select("Model", "model", ["sentiment", "embedding"], "sentiment")}<p>Release selection · pinned at ingress</p></div><label for="input">Input text</label><textarea id="input" rows="4" required maxlength="4096">The service was excellent.</textarea><button>Run inference</button></form>`,
    ) +
    box(
      "Gateway response",
      '<pre aria-live="polite">Awaiting a request.</pre>',
    );
  body.querySelector("form")!.onsubmit = async (e) => {
    e.preventDefault();
    const out = body.querySelector("pre")!,
      button = body.querySelector("button")!;
    button.disabled = true;
    out.textContent = "Running…";
    const start = performance.now();
    try {
      const result = await api<unknown>(
        "/api/predict/" + field("model").value,
        signal,
        JSON.stringify({ text: body.querySelector("textarea")!.value }),
      );
      out.textContent = `Round trip ${fmt(performance.now() - start)} ms\n\n${JSON.stringify(result, null, 2)}`;
    } catch (err) {
      out.textContent = String(err);
    } finally {
      button.disabled = false;
    }
  };
}
function simulate(body: HTMLElement) {
  let stage = 0;
  const steps = [
    "Gateway",
    "Queue",
    "Scheduler",
    "Router",
    "Workers",
    "Response",
  ];
  const notes = [
    "Four example callers submit compatible items.",
    "Items A, B, C and D wait in the same versioned FIFO.",
    "With room in their budgets, A+B and C+D form two batches.",
    "The pool reserves an eligible slot for each batch.",
    "Worker 1 executes A+B. Worker 2 executes C+D.",
    "Each caller receives its own identified result.",
  ];
  const groups = [
    ["Caller A", "Caller B", "Caller C", "Caller D"],
    ["FIFO  ·  A → B → C → D"],
    ["Batch 1  ·  A + B", "Batch 2  ·  C + D"],
    ["Reserved slot 1  ·  A + B", "Reserved slot 2  ·  C + D"],
    ["Worker 1  ·  A + B", "Worker 2  ·  C + D"],
    ["Reply A", "Reply B", "Reply C", "Reply D"],
  ];
  function step() {
    body.innerHTML = box(
      "Two batches · two workers",
      `<div class="steps">${steps.map((s, i) => `<span class="${i === stage ? "on" : ""}">${s}</span>`).join("")}</div><div class="packet-row">${groups[stage].map((g) => `<strong>${g}</strong>`).join("")}</div><p aria-live="polite">${notes[stage]}</p><button>${stage === 5 ? "Replay" : "Next step"}</button>`,
    );
    body.querySelector("button")!.onclick = () => {
      stage = (stage + 1) % 6;
      step();
    };
  }
  step();
}
function livePanel(live: Live, workersOnly: boolean) {
  const vals = (k: string) => live.samples.filter((s) => s.labels.series === k);
  const val = (k: string) => vals(k)[0]?.value;
  const coverage = vals("coverage"),
    complete = coverage.length === 2 && coverage.every((s) => s.value === 1);
  const workers = vals("ready");
  const lookup = (k: string, id: string) =>
    vals(k).find((s) => s.labels.instance === id)?.value;
  const workerTable = box(
    "Worker processes",
    table(
      [
        "Pod",
        "Model",
        "Release",
        "Ready",
        "Active calls",
        "CPU cores",
        "RSS MiB",
        "Mean batch¹",
      ],
      workers.map((s) => {
        const id = s.labels.instance;
        return [
          id,
          s.labels.model,
          s.labels.version,
          s.value === 1 ? "Ready" : "Unready",
          fmt(lookup("active", id), 0),
          fmt(lookup("cpu", id), 2),
          fmt(lookup("rss", id)),
          fmt(lookup("workerBatch", id), 2),
        ];
      }),
    ) +
      "<p>¹ Executed items per call over one minute. Queues belong to gateways.</p>",
  );
  if (workersOnly) return workerTable;
  const tiles = [
    metric("Completed", fmt(val("throughput"), 2), "req/s"),
    metric("Timely at gateway", fmt(val("goodput"), 2), "req/s"),
    metric("p95 latency", fmt(val("p95")), "ms"),
    metric("p99 latency", fmt(val("p99")), "ms"),
    metric(
      "Ready workers",
      workers.length
        ? String(workers.filter((s) => s.value === 1).length)
        : "—",
    ),
    metric("Non-200", fmt(val("errors")), "%"),
    metric("Queued", fmt(val("queue"), 0), "items"),
    metric("Mean batch", fmt(val("batch"), 2), "items"),
    metric("Batch cap used", fmt(val("fill")), "%"),
  ];
  const points: Point[] = live.history
    .filter((p): p is Point => p[1] !== null)
    .map(([t, v]) => [t - live.at, v]);
  const buckets = vals("buckets")
    .filter((s) => Number.isFinite(Number(s.labels.le)) && s.value !== null)
    .sort((a, b) => Number(a.labels.le) - Number(b.labels.le));
  return (
    (complete
      ? ""
      : '<p class="warning">Gateway scrape coverage is incomplete. Totals can undercount.</p>') +
    `<div class="grid">${tiles.join("")}</div>` +
    box(
      "Request throughput",
      chart(
        [{ name: "All terminal outcomes", points }],
        "Seconds before snapshot",
        "requests / s",
      ),
    ) +
    box(
      "Latency distribution",
      chart(
        [
          {
            name: "Cumulative completion rate",
            points: buckets.map(
              (s) => [Number(s.labels.le) * 1000, s.value!] as Point,
            ),
          },
        ],
        "Gateway latency upper bound (ms)",
        "requests / s",
      ),
    ) +
    workerTable
  );
}
type DriftFeature = {
  bins: string[];
  current: number[];
  reference: number[] | null;
  score: number | null;
  threshold: number | null;
};
type DriftWindow = {
  start: number;
  end: number;
  version: string;
  state: string;
  reason: string;
  offered: number;
  sample_count: number;
  available_sources: number;
  expected_sources: number;
  completion_fraction: number | null;
  reference_id: string | null;
  features: Record<string, DriftFeature>;
};
type DriftHistory = {
  windows: DriftWindow[];
  alerts: {
    key: string;
    opened: number;
    recovered: number | null;
    features: string[];
  }[];
};
function driftPanel(
  history: DriftHistory,
  body: HTMLElement,
  selected: string,
  selectWindow: (window: string) => void,
) {
  const latest =
    history.windows.find((w) => w.reference_id !== null) ?? history.windows[0];
  if (!latest) {
    body.innerHTML =
      "<p>No drift windows recorded. Start the Stage 9 monitor to populate this view.</p>";
    return;
  }
  const clock = (t: number) =>
    new Date(t * 1000).toISOString().replace("T", " ").replace(".000Z", " UTC");
  const stale =
    Date.now() / 1000 - latest.end > 60
      ? '<p class="warning">Collector history is stale. Showing recorded windows.</p>'
      : "";
  const label = (w: DriftWindow) =>
    clock(w.start) + " · " + w.version + " · " + w.state;
  const inspected =
    history.windows.find((w) => label(w) === selected) ?? latest;
  const metrics = [
    metric("State", inspected.state),
    metric("Completed", String(inspected.sample_count)),
    metric("Eligible", String(inspected.offered)),
    metric(
      "Gateway coverage",
      inspected.available_sources + "/" + inspected.expected_sources,
    ),
    metric(
      "Completion",
      fmt(
        inspected.completion_fraction == null
          ? null
          : inspected.completion_fraction * 100,
      ),
      "%",
    ),
  ];
  const features = Object.entries(inspected.features)
    .map(([name, feature]) => {
      const share = (values: number[] | null, index: number) => {
        const n = values?.reduce((a, b) => a + b, 0) ?? 0;
        if (!values || !n) return "—";
        const percent = (100 * values[index]) / n;
        return `<meter min="0" max="100" value="${percent}" aria-label="Share of samples"></meter> ${fmt(percent)}%`;
      };
      const bins =
        "<table><thead><tr><th>Bin</th><th>Window</th><th>Reference</th></tr></thead><tbody>" +
        feature.bins
          .map(
            (bin, i) =>
              `<tr><td>${esc(bin)}</td><td>${share(feature.current, i)}</td><td>${share(feature.reference, i)}</td></tr>`,
          )
          .join("") +
        "</tbody></table>";
      return box(
        name,
        "<p>Jensen–Shannon divergence " +
          fmt(feature.score, 4) +
          " · threshold " +
          fmt(feature.threshold, 4) +
          "</p>" +
          bins,
      );
    })
    .join("");
  body.innerHTML =
    stale +
    select(
      "Inspect window",
      "drift-window",
      ["Latest window", ...history.windows.map(label)],
      selected,
    ) +
    '<div class="grid">' +
    metrics.join("") +
    "</div><p>" +
    esc(inspected.reason) +
    " · " +
    esc(inspected.reference_id ?? "unreferenced") +
    " · " +
    esc(clock(inspected.start)) +
    " to " +
    esc(clock(inspected.end)) +
    "</p>" +
    features +
    box(
      "Recent windows",
      table(
        ["Start", "Version", "State", "Samples", "Gateways"],
        history.windows.map((w) => [
          clock(w.start),
          w.version,
          w.state,
          w.sample_count,
          w.available_sources + "/" + w.expected_sources,
        ]),
      ),
    ) +
    box(
      "Alert history",
      table(
        ["Opened", "Features", "Recovered"],
        history.alerts.map((a) => [
          clock(a.opened),
          a.features.join(", "),
          a.recovered ? clock(a.recovered) : "Open",
        ]),
      ),
    );
  field("drift-window").onchange = () =>
    selectWindow(field("drift-window").value);
}

async function load() {
  controller.abort();
  clearTimeout(timer);
  controller = new AbortController();
  const signal = controller.signal;
  const name =
    views.find((v) => slug(v) === location.hash.slice(1)) ?? "Benchmark lab";
  document.querySelector("nav")!.innerHTML = views
    .map(
      (v) =>
        `<a href="#${slug(v)}" ${v === name ? 'aria-current="page"' : ""}>${v}</a>`,
    )
    .join("");
  document.querySelector("#where")!.textContent = name;
  const mode =
    name === "Benchmark lab"
      ? "RECORDED TRIALS"
      : name === "System visualizer"
        ? "SIMULATION"
        : "LIVE LAB";
  view.innerHTML = `<div class="mode">${mode}</div><h1>${name}</h1><p>${descriptions[name]}</p><div id="body">Loading…</div>`;
  const body = view.querySelector<HTMLElement>("#body")!;
  if (name === "Playground") {
    playground(body, signal);
    return;
  }
  if (name === "System visualizer") {
    simulate(body);
    return;
  }
  let inspectedDriftWindow = "Latest window";
  async function refresh() {
    try {
      if (name === "Benchmark lab") {
        const [rows, scaling, final] = await Promise.all([
          api<Trial[]>("/api/trials", signal),
          api<Scaling>("/api/scaling", signal),
          api<FinalStudy | null>("/api/final-study", signal),
        ]);
        benchmark(rows, scaling, final, body);
        return;
      }
      if (name === "Drift") {
        const history = await api<DriftHistory>("/api/drift", signal);
        const render = (selection: string) => {
          inspectedDriftWindow = selection;
          driftPanel(history, body, selection, render);
        };
        render(inspectedDriftWindow);
      } else if (name === "Models") {
        const rows = await api<Model[]>("/api/models", signal);
        body.innerHTML =
          box(
            "Registry inventory",
            table(
              [
                "Model",
                "Release",
                "Stable",
                "Condition",
                "Ready / desired",
                "Precision",
                "Schema",
              ],
              rows.map((m) => [
                m.model,
                m.version,
                m.stable ? "Yes" : "No",
                m.condition,
                `${m.ready ?? "—"} / ${m.desired_replicas ?? "—"}`,
                m.precision,
                m.schema_revision,
              ]),
            ),
          ) +
          rows
            .map((m) =>
              box(
                m.model + " / " + m.version,
                `<p>${esc(m.source)}</p><pre>SHA-256  ${esc(m.digest)}\nProfile  ${esc(JSON.stringify(m.profile))}</pre>`,
              ),
            )
            .join("");
      } else {
        const [live, events] = await Promise.allSettled([
          api<Live>("/api/live", signal),
          api<EventRow[]>("/api/events", signal),
        ]);
        body.innerHTML =
          (live.status === "fulfilled"
            ? livePanel(live.value, name === "Workers")
            : `<p class="warning">${esc(live.reason)}</p>`) +
          box(
            "Recent cluster events",
            events.status === "fulfilled"
              ? table(
                  ["Time", "Reason", "Object"],
                  events.value.map((e) => [e.time, e.reason, e.object]),
                )
              : "<p>Cluster event source unavailable.</p>",
          );
      }
    } catch (err) {
      if (!signal.aborted) body.textContent = String(err);
    }
    if (!signal.aborted && name !== "Benchmark lab")
      timer = setTimeout(refresh, 5000);
  }
  await refresh();
}
window.addEventListener("hashchange", load);
void load();
