import exec from 'k6/execution';
import http from 'k6/http';
import { Counter, Rate, Trend } from 'k6/metrics';

const workload = JSON.parse(open('../workload.json'));
const corpus = JSON.parse(open('../../fixtures/sentiment/replay.json'));
const manifest = JSON.parse(open('../../fixtures/sentiment/manifest.json'));
const profile = __ENV.RELAY_PROFILE || 'steady';
const baseURL = (__ENV.RELAY_BASE_URL || 'http://127.0.0.1:8080').replace(/\/+$/, '');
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
    duration: profile === 'smoke' ? '3s' : generator.steady_duration,
  };
}

export const options = {
  scenarios: { sentiment: scenario() },
  thresholds: {
    dropped_iterations: ['count==0'],
    ...(profile === 'trace' ? {} : {
      relay_valid_prediction: ['rate>=' + thresholds.success_rate],
      relay_client_latency_ms: ['p(95)<=' + thresholds.p95_ms],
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
    typeof body.request_id === 'string' && body.request_id.length > 0 &&
    body.model === workload.model &&
    typeof body.version === 'string' && body.version.length > 0 &&
    (!__ENV.RELAY_EXPECTED_VERSION || body.version === __ENV.RELAY_EXPECTED_VERSION) &&
    ['negative', 'positive'].includes(prediction.label) &&
    typeof prediction.confidence === 'number' &&
    prediction.confidence >= 0 && prediction.confidence <= 1
  );
}

export default function () {
  const offset = manifest.replay.order_seed;
  const sample = corpus[(exec.scenario.iterationInTest + offset) % corpus.length];
  issued.add(1);
  const started = Date.now();
  const response = http.post(
    baseURL + '/v1/models/' + workload.model + '/predict',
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
  const good = isValidPrediction(response);
  latency.add(elapsed);
  valid.add(good);
  timely.add(good && elapsed <= thresholds.p95_ms ? 1 : 0);
}
