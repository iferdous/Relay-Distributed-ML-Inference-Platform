import predict, { options as base } from './sentiment.js';

const common = {
  executor: 'constant-arrival-rate',
  timeUnit: '1s',
  preAllocatedVUs: 12,
  maxVUs: 120,
  gracefulStop: '1s',
};

export const options = {
  ...base,
  thresholds: {
    dropped_iterations: ['count==0'],
    relay_golden_mismatches: ['count==0'],
  },
  scenarios: {
    before: { ...common, rate: 6, duration: '5s' },
    burst: { ...common, preAllocatedVUs: 80, rate: 100, duration: '7s', startTime: '5s' },
    recovered: { ...common, rate: 6, duration: '9s', startTime: '12s' },
  },
};

export default predict;
