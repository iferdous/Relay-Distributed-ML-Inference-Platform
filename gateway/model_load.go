package gateway

import (
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/prometheus/client_golang/prometheus"
)

type modelLoadCollector struct {
	gateway            *Gateway
	queue, active, age *prometheus.Desc
}

func registerModelLoad(g *Gateway) {
	labels := []string{"model", "version"}
	g.RegisterCollector(&modelLoadCollector{
		gateway: g,
		queue:   prometheus.NewDesc("relay_model_queue_items", "Currently queued inference items by resolved model version.", labels, nil),
		active:  prometheus.NewDesc("relay_model_inflight_items", "Items holding an active scheduler dispatch by resolved model version.", labels, nil),
		age:     prometheus.NewDesc("relay_model_oldest_queue_seconds", "Age of the oldest queued item by resolved model version.", labels, nil),
	})
}

func (c *modelLoadCollector) Describe(out chan<- *prometheus.Desc) {
	out <- c.queue
	out <- c.active
	out <- c.age
}

func (c *modelLoadCollector) Collect(out chan<- prometheus.Metric) {
	keys := []batcher.Key{sentimentKey}
	if c.gateway.cfg.Catalog != nil {
		keys = c.gateway.cfg.Catalog.Keys()
	}
	loads := c.gateway.scheduler.Load(time.Now())
	for _, key := range keys {
		load := loads[key]
		out <- prometheus.MustNewConstMetric(c.queue, prometheus.GaugeValue, float64(load.Queued), key.Model, key.Version)
		out <- prometheus.MustNewConstMetric(c.active, prometheus.GaugeValue, float64(load.Active), key.Model, key.Version)
		out <- prometheus.MustNewConstMetric(c.age, prometheus.GaugeValue, load.Oldest.Seconds(), key.Model, key.Version)
	}
}
