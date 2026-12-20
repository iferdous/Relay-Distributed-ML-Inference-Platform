package gateway

import (
	"strconv"

	"github.com/prometheus/client_golang/prometheus"
)

var latencyBuckets = []float64{.001, .003, .005, .01, .025, .05, .075, .1, .15, .2, .25, .3, .4, .5, 1}

type metrics struct {
	registry      *prometheus.Registry
	modelRequests *prometheus.CounterVec
	timely        prometheus.Counter
	modelTime     *prometheus.HistogramVec
	requests      *prometheus.CounterVec
	demand        *prometheus.CounterVec
	admitted      prometheus.Counter
	inflight      prometheus.Gauge
	httpTime      prometheus.Histogram
	rpcTime       prometheus.Histogram
	worker        *prometheus.HistogramVec
}

func newMetrics() *metrics {
	m := &metrics{
		registry: prometheus.NewRegistry(),
		timely:   prometheus.NewCounter(prometheus.CounterOpts{Name: "relay_gateway_timely_successes_total", Help: "Successful predictions completed at the gateway within 250 milliseconds."}),
		modelRequests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_gateway_model_requests_total", Help: "Terminal outcomes by resolved model version.",
		}, []string{"model", "version", "status"}),
		modelTime: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "relay_gateway_model_duration_seconds", Help: "Prediction latency by resolved model version.", Buckets: latencyBuckets,
		}, []string{"model", "version"}),
		requests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_gateway_requests_total", Help: "Terminal prediction outcomes.",
		}, []string{"status", "outcome"}),
		demand: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_valid_prediction_requests_total", Help: "Validated prediction demand before admission.",
		}, []string{"model", "version"}),
		admitted: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "relay_gateway_admitted_total", Help: "Prediction calls admitted to the worker path.",
		}),
		inflight: prometheus.NewGauge(prometheus.GaugeOpts{
			Name: "relay_gateway_inflight", Help: "Currently admitted prediction calls.",
		}),
		httpTime: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "relay_gateway_http_duration_seconds", Help: "Gateway processing duration for prediction calls.", Buckets: latencyBuckets,
		}),
		rpcTime: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "relay_gateway_worker_rpc_duration_seconds", Help: "Time in the worker RPC.", Buckets: latencyBuckets,
		}),
		worker: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "relay_worker_phase_duration_seconds", Help: "Verified worker phase durations observed by the gateway.", Buckets: latencyBuckets,
		}, []string{"phase"}),
	}
	m.demand.WithLabelValues(modelName, modelVersion)
	m.registry.MustRegister(m.timely, m.modelRequests, m.modelTime, m.requests, m.demand, m.admitted, m.inflight, m.httpTime, m.rpcTime, m.worker)
	return m
}

func (m *metrics) finish(status int, outcome string, seconds float64) {
	m.requests.WithLabelValues(strconv.Itoa(status), outcome).Inc()
	m.httpTime.Observe(seconds)
	if status == 200 && seconds <= .250 {
		m.timely.Inc()
	}
}
