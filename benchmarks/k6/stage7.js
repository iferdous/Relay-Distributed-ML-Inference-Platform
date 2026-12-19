import prediction, { options as base } from './sentiment.js';

const phases = JSON.parse(__ENV.RELAY_STAGE7_PHASES || open('../stage7/trace.json'));
let start = 0;
const scenarios = {};
for (const { phase, seconds, rate } of phases) {
  if (!Number.isSafeInteger(seconds) || seconds < 1 || !Number.isSafeInteger(rate) || rate < 1 || phase in scenarios) {
    throw new Error('Invalid Stage 7 arrival phase');
  }
  scenarios[phase] = {
    executor: 'constant-arrival-rate',
    timeUnit: '1s',
    startTime: `${start}s`,
    rate,
    duration: `${seconds}s`,
    gracefulStop: '1s',
    preAllocatedVUs: Math.max(8, rate * 2),
    maxVUs: Math.max(12, rate * 3),
  };
  start += seconds;
}

export const options = {
  ...base,
  scenarios,
  thresholds: { dropped_iterations: ['count==0'], relay_golden_mismatches: ['count==0'] },
};

export default prediction;
