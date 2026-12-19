import exec from 'k6/execution';
import http from 'k6/http';
import { Counter, Rate, Trend } from 'k6/metrics';

const workload = JSON.parse(open('../workload.json'));
const corpus = JSON.parse(open('../../fixtures/sentiment/replay.json'));
const manifest = JSON.parse(open('../../fixtures/sentiment/manifest.json'));
const checkGoldens = __ENV.RELAY_CHECK_GOLDENS === '1';
const goldens = JSON.parse(open('../../fixtures/sentiment/contract-cases.json'))
  .filter((fixture) => fixture.expected_label);
const profile = __ENV.RELAY_PROFILE || 'steady';
const baseURLs = (__ENV.RELAY_BASE_URLS || __ENV.RELAY_BASE_URL || 'http://127.0.0.1:8080')
  .split(',').map((url) => url.replace(/\/+$/, ''));
const rate = Number(__ENV.RELAY_STEADY_RPS || workload.generator.steady_rate_per_second);
const { thresholds, generator } = workload;

if (!['steady', 'trace', 'smoke'].includes(profile)) {
  throw new Error('RELAY_PROFILE must be steady, trace, or smoke');
}
if (!Number.isSafeInteger(rate) || rate < 1) {
  throw new Error('RELAY_STEADY_RPS must be a positive integer');
}

const issued = new Counter('relay_issued');
const valid = new Rate('relay_valid_prediction');
const timely = new Counter('relay_timely_predictions');
const goldenChecks = new Counter('relay_golden_checks');
const goldenMismatches = new Counter('relay_golden_mismatches');
const latency = new Trend('relay_client_latency_ms', true);

function scenario() {
  const common = {
    timeUnit: '1s',
    preAllocatedVUs: generator.pre_allocated_vus,
    maxVUs: generator.max_vus,
  };
  if (profile === 'trace') {
    return {
      ...common,
      executor: 'ramping-arrival-rate',
      startRate: generator.trace_start_rate,
      stages: workload.trace.map(({ duration, target }) => ({ duration, target })),
    };
  }

  return {
    ...common,
    executor: 'constant-arrival-rate',
    rate: profile === 'smoke' ? 1 : rate,
    duration: profile === 'smoke' ? '3s' : (__ENV.RELAY_STEADY_DURATION || generator.steady_duration),
  };
}

export const options = {
  scenarios: { sentiment: scenario() },
  thresholds: {
    dropped_iterations: ['count==0'],
    ...(checkGoldens ? { relay_golden_mismatches: ['count==0'] } : {}),
    ...(profile === 'trace' ? {} : {
      relay_valid_prediction: ['rate>=' + thresholds.success_rate],
      ...(__ENV.RELAY_WARMUP_ONLY === '1' ? {} : { relay_client_latency_ms: ['p(95)<=' + thresholds.p95_ms] }),
    }),
  },
  systemTags: ['scenario', 'status', 'error_code'],
};

function isValidPrediction(response) {
  if (response.status !== 200) return false;
  let body;
  try {
    body = response.json();
  } catch (_) {
    return false;
  }
  const prediction = body && body.prediction;
  return Boolean(
    prediction &&
    Object.keys(body).length === 4 &&
    Object.keys(prediction).length === 2 &&
    typeof body.request_id === 'string' && body.request_id.length > 0 && body.request_id.length <= 128 &&
    body.model === workload.model &&
    typeof body.version === 'string' && body.version.length > 0 && body.version.length <= 128 &&
    (!__ENV.RELAY_EXPECTED_VERSION || body.version === __ENV.RELAY_EXPECTED_VERSION) &&
    ['negative', 'positive'].includes(prediction.label) &&
    typeof prediction.confidence === 'number' &&
    prediction.confidence >= 0 && prediction.confidence <= 1
  );
}

export default function () {
  const iteration = exec.scenario.iterationInTest;
  const goldenInterval = workload.baseline.golden_every_n_requests;
  const golden = checkGoldens && iteration % goldenInterval === 0
    ? goldens[Math.floor(iteration / goldenInterval) % goldens.length]
    : null;
  const replayIndex = checkGoldens ? iteration - Math.ceil(iteration / goldenInterval) : iteration;
  const sample = golden ? golden.body : corpus[(replayIndex + manifest.replay.order_seed) % corpus.length];
  issued.add(1);
  const started = Date.now();
  const response = http.post(
    baseURLs[iteration % baseURLs.length] + '/v1/models/' + workload.model + '/predict',
    JSON.stringify({ text: sample.text }),
    {
      headers: {
        'Content-Type': 'application/json',
        'X-Relay-Timeout-Ms': String(thresholds.request_deadline_ms),
      },
      timeout: thresholds.client_timeout_ms + 'ms',
    },
  );
  const elapsed = Date.now() - started;
  let good = isValidPrediction(response);
  if (golden) {
    goldenChecks.add(1);
    const mismatch = good && response.json('prediction.label') !== golden.expected_label;
    goldenMismatches.add(mismatch ? 1 : 0);
    good = good && !mismatch;
  }
  latency.add(elapsed);
  valid.add(good);
  timely.add(good && elapsed <= thresholds.p95_ms ? 1 : 0);
}
