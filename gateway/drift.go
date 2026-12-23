package gateway

import (
	"crypto/rand"
	"maps"
	"net/http"
	"strconv"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/prometheus/client_golang/prometheus"
)

const driftWindowSeconds = 20
const driftRetainedWindows = 12
const driftMaximumVersions = 8
const driftFeatureSchema = "sentiment-distribution-v1"

type driftCounts struct {
	Offered    int    `json:"offered"`
	Length     [4]int `json:"length"`
	Truncation [2]int `json:"truncation"`
	Label      [2]int `json:"label"`
}

type driftEvent struct {
	window    int64
	version   string
	completed bool
	length    int
	truncated bool
	positive  bool
}

type driftCollector struct {
	events chan driftEvent
	stop   chan struct{}
	done   chan struct{}
	once   sync.Once

	boot   string
	bootAt int64
	mu     sync.RWMutex
	counts map[int64]map[string]driftCounts

	lastLoss atomic.Int64
	dropped  prometheus.Counter
}

func newDriftCollector() *driftCollector {
	d := &driftCollector{
		events: make(chan driftEvent, 512), stop: make(chan struct{}), done: make(chan struct{}),
		boot: rand.Text(), bootAt: time.Now().UnixNano(),
		counts: make(map[int64]map[string]driftCounts),
		dropped: prometheus.NewCounter(prometheus.CounterOpts{
			Name: "relay_drift_events_dropped_total", Help: "Reduced drift observations discarded by the bounded collector.",
		}),
	}
	go d.run()
	return d
}

func driftWindow(t time.Time) int64 {
	return t.Unix() / driftWindowSeconds * driftWindowSeconds
}

func (d *driftCollector) lost(window int64) {
	d.dropped.Inc()
	for previous := d.lastLoss.Load(); window > previous; previous = d.lastLoss.Load() {
		if d.lastLoss.CompareAndSwap(previous, window) {
			break
		}
	}
}

func (d *driftCollector) enqueue(e driftEvent) {
	select {
	case d.events <- e:
	default:
		d.lost(e.window)
	}
}

func (d *driftCollector) run() {
	defer close(d.done)
	for {
		select {
		case <-d.stop:
			return
		case e := <-d.events:
			d.aggregate(e)
		}
	}
}

func (d *driftCollector) close() {
	d.once.Do(func() { close(d.stop) })
	<-d.done
}

func (d *driftCollector) aggregate(e driftEvent) {
	d.mu.Lock()
	defer d.mu.Unlock()
	oldest := driftWindow(time.Now()) - (driftRetainedWindows-1)*driftWindowSeconds
	if e.window < oldest {
		d.lost(e.window)
		return
	}
	if d.counts[e.window] == nil {
		for window := range d.counts {
			if window < oldest {
				delete(d.counts, window)
			}
		}
		d.counts[e.window] = make(map[string]driftCounts)
	}
	versions := d.counts[e.window]
	count, exists := versions[e.version]
	if !exists && len(versions) == driftMaximumVersions {
		d.lost(e.window)
		return
	}
	if e.completed {
		count.Length[e.length]++
		if e.truncated {
			count.Truncation[1]++
		} else {
			count.Truncation[0]++
		}
		if e.positive {
			count.Label[1]++
		} else {
			count.Label[0]++
		}
	} else {
		count.Offered++
	}
	versions[e.version] = count
}

func sentimentDriftEvent(key batcher.Key, at time.Time) driftEvent {
	return driftEvent{window: driftWindow(at), version: key.Version}
}

func (e driftEvent) success(text string, result batcher.Result) driftEvent {
	n := utf8.RuneCountInString(text)
	switch {
	case n < 64:
		e.length = 0
	case n < 160:
		e.length = 1
	case n < 400:
		e.length = 2
	default:
		e.length = 3
	}
	e.completed, e.truncated, e.positive = true, result.Truncated, result.Label == "positive"
	return e
}

func (d *driftCollector) snapshot(w http.ResponseWriter, r *http.Request) {
	start, err := strconv.ParseInt(r.URL.Query().Get("start"), 10, 64)
	current := driftWindow(time.Now())
	if err != nil || start%driftWindowSeconds != 0 || start >= current ||
		start < current-(driftRetainedWindows-1)*driftWindowSeconds {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "request a retained, completed UTC window"})
		return
	}
	d.mu.RLock()
	counts := maps.Clone(d.counts[start])
	d.mu.RUnlock()
	if counts == nil {
		counts = map[string]driftCounts{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"schema": driftFeatureSchema, "start": start, "seconds": driftWindowSeconds,
		"boot": d.boot, "boot_at_unix_ns": d.bootAt, "last_loss_window": d.lastLoss.Load(),
		"pending": len(d.events), "versions": counts,
	})
}
