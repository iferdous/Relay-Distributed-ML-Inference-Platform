package gateway

import (
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/prometheus/client_golang/prometheus"
)

type batchMetrics struct {
	sizes         prometheus.Histogram
	formation     prometheus.Histogram
	capacityWait  prometheus.Histogram
	dispatch      *prometheus.CounterVec
	budgetLimited prometheus.Counter
}

func newBatchMetrics(registry *prometheus.Registry) *batchMetrics {
	m := &batchMetrics{
		sizes: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "relay_batcher_batch_size", Help: "Items per dispatched batch.",
			Buckets: []float64{1, 2, 3, 4, 6, 8, 12, 16, 24, 32},
		}),
		formation: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "relay_batcher_formation_seconds", Help: "Per-item wait until its batch is eligible.",
			Buckets: latencyBuckets,
		}),
		capacityWait: prometheus.NewHistogram(prometheus.HistogramOpts{
			Name: "relay_batcher_capacity_wait_seconds", Help: "Per-item wait after eligibility until a worker slot is reserved.",
			Buckets: latencyBuckets,
		}),
		budgetLimited: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "relay_batcher_budget_limited_dispatches_total",
			Help: "Batches narrowed to preserve an estimated caller latency budget.",
		}),
		dispatch: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "relay_batcher_dispatches_total", Help: "Batches dispatched by their first eligibility trigger.",
		}, []string{"reason"}),
	}
	registry.MustRegister(m.sizes, m.formation, m.capacityWait, m.dispatch, m.budgetLimited)
	return m
}

func (m *batchMetrics) observe(batch batcher.Dispatch) {
	m.sizes.Observe(float64(batch.Items))
	m.dispatch.WithLabelValues(batch.Reason).Inc()
	if batch.BudgetLimited {
		m.budgetLimited.Inc()
	}
	for _, wait := range batch.FormationWait {
		m.formation.Observe(wait.Seconds())
	}
	for _, wait := range batch.CapacityWait {
		m.capacityWait.Observe(wait.Seconds())
	}
}

func registerBatchGauges(registry *prometheus.Registry, scheduler *batcher.Scheduler, cap int) {
	registry.MustRegister(
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "relay_batcher_configured_cap", Help: "Maximum items allowed in a scheduled batch."}, func() float64 { return float64(cap) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{
			Name: "relay_batcher_queued_items", Help: "Pending requests in compatible queues.",
		}, func() float64 { return float64(scheduler.Stats().QueuedItems) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{
			Name: "relay_batcher_queued_bytes", Help: "Approximate queued input bytes and request IDs.",
		}, func() float64 { return float64(scheduler.Stats().QueuedBytes) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{
			Name: "relay_batcher_inflight_batches", Help: "Reserved worker RPC slots.",
		}, func() float64 { return float64(scheduler.Stats().ActiveBatches) }),
	)
}
