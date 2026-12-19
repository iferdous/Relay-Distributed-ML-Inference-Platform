package gateway

import (
	"strconv"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
	"github.com/prometheus/client_golang/prometheus"
)

type replicaMetrics struct {
	attempts, items, refusals, retryDecisions *prometheus.CounterVec
	latency                                   *prometheus.HistogramVec
}

func newReplicaMetrics(registry *prometheus.Registry, pool *routing.Pool) *replicaMetrics {
	m := &replicaMetrics{
		attempts: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_route_attempts_total", Help: "Inference RPC attempts by replica and gRPC outcome.",
		}, []string{"worker", "attempt", "code"}),
		items: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_route_items_total", Help: "Items issued to each replica including retry work.",
		}, []string{"worker", "attempt"}),
		refusals: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_route_refusals_total", Help: "Batch dispatch refusals before a worker RPC.",
		}, []string{"reason"}),
		retryDecisions: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_route_retry_decisions_total", Help: "Decisions following an unavailable worker RPC.",
		}, []string{"decision"}),
		latency: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "relay_route_rpc_duration_seconds", Help: "Inference RPC latency by configured replica.",
			Buckets: latencyBuckets,
		}, []string{"worker"}),
	}
	registry.MustRegister(m.attempts, m.items, m.refusals, m.retryDecisions, m.latency, newPoolCollector(pool))
	return m
}

func (m *replicaMetrics) observe(worker string, number int, code string, items int, duration time.Duration) {
	attempt := strconv.Itoa(number)
	m.attempts.WithLabelValues(worker, attempt, code).Inc()
	m.items.WithLabelValues(worker, attempt).Add(float64(items))
	m.latency.WithLabelValues(worker).Observe(duration.Seconds())
}

type poolCollector struct {
	pool                         *routing.Pool
	state, slots, batches, items *prometheus.Desc
}

func newPoolCollector(pool *routing.Pool) *poolCollector {
	worker := []string{"worker"}
	return &poolCollector{
		pool:    pool,
		state:   prometheus.NewDesc("relay_route_worker_state", "Current readiness state of a configured replica.", []string{"worker", "state"}, nil),
		slots:   prometheus.NewDesc("relay_route_worker_slots", "Last advertised replica capacity.", worker, nil),
		batches: prometheus.NewDesc("relay_route_worker_reserved_batches", "Active batch reservations on the current replica process.", worker, nil),
		items:   prometheus.NewDesc("relay_route_worker_reserved_items", "Active item reservations on the current replica process.", worker, nil),
	}
}

func (c *poolCollector) Describe(out chan<- *prometheus.Desc) {
	out <- c.state
	out <- c.slots
	out <- c.batches
	out <- c.items
}

func (c *poolCollector) Collect(out chan<- prometheus.Metric) {
	for _, worker := range c.pool.Snapshot() {
		out <- prometheus.MustNewConstMetric(c.state, prometheus.GaugeValue, 1, worker.Name, worker.Status)
		out <- prometheus.MustNewConstMetric(c.slots, prometheus.GaugeValue, float64(worker.Slots), worker.Name)
		out <- prometheus.MustNewConstMetric(c.batches, prometheus.GaugeValue, float64(worker.Batches), worker.Name)
		out <- prometheus.MustNewConstMetric(c.items, prometheus.GaugeValue, float64(worker.Items), worker.Name)
	}
}
