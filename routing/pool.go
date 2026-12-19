// Package routing reserves capacity across a bounded set of private worker endpoints.
package routing

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const (
	RoundRobin       = "round-robin"
	LeastOutstanding = "least-outstanding"
)

var ErrSaturated = errors.New("all compatible replicas are occupied")

type Endpoint struct {
	Name   string
	Client relayv1.InferenceClient
}

type Config struct {
	Policy                                  string
	Interval, Timeout, StaleAfter, Cooldown time.Duration
	FailureThreshold                        int
}

type Pool struct {
	cfg     Config
	log     *slog.Logger
	mu      sync.Mutex
	workers []*worker
	cursor  int
	changed chan struct{}
	ctx     context.Context
	cancel  context.CancelFunc
	done    sync.WaitGroup
}

type worker struct {
	Endpoint
	generation *instance
	state      string
	observed   time.Time
	target     Target
	stop       context.CancelFunc
	close      func() error
	closeTimer *time.Timer
	active     int
	retired    bool
}

// A new process at the same address gets its own accounting. Old reservations
// can only release their original generation.
type instance struct {
	id                              string
	key                             batcher.Key
	maxBatch, slots, batches, items int
	failures                        int
	quarantineUntil                 time.Time
}

type State struct {
	Name, Status          string
	Slots, Batches, Items int
}

func New(cfg Config, endpoints []Endpoint, log *slog.Logger) (*Pool, error) {
	if cfg.Policy != RoundRobin && cfg.Policy != LeastOutstanding {
		return nil, fmt.Errorf("unknown routing policy %q", cfg.Policy)
	}
	if len(endpoints) > 32 || cfg.Timeout <= 0 || cfg.Interval <= 0 ||
		cfg.StaleAfter <= cfg.Interval+cfg.Timeout || cfg.Cooldown <= 0 || cfg.FailureThreshold < 2 {
		return nil, errors.New("invalid replica count, health timing or quarantine threshold")
	}
	p := &Pool{cfg: cfg, log: log, changed: make(chan struct{})}
	names := make(map[string]bool)
	for _, e := range endpoints {
		if e.Client == nil || e.Name == "" || names[e.Name] {
			return nil, fmt.Errorf("invalid or duplicate replica name %q", e.Name)
		}
		names[e.Name] = true
		p.workers = append(p.workers, &worker{Endpoint: e, state: "probing"})
	}
	ctx, cancel := context.WithCancel(context.Background())
	p.ctx, p.cancel = ctx, cancel
	for _, w := range p.workers {
		p.start(w)
	}
	return p, nil
}

func (p *Pool) Close() {
	p.mu.Lock()
	p.cancel()
	for _, w := range p.workers {
		p.closeWorker(w)
	}
	p.workers = nil
	p.notify()
	p.mu.Unlock()
	p.done.Wait()
}

func (p *Pool) start(w *worker) {
	ctx, cancel := context.WithCancel(p.ctx)
	w.stop = cancel
	p.done.Go(func() { p.watch(ctx, w) })
}

func (p *Pool) watch(ctx context.Context, w *worker) {
	ticker := time.NewTicker(p.cfg.Interval)
	defer ticker.Stop()
	for {
		call, cancel := context.WithTimeout(ctx, p.cfg.Timeout)
		reply, err := w.Client.Describe(call, &relayv1.DescribeRequest{})
		cancel()
		if ctx.Err() != nil {
			return
		}
		p.update(w, reply, err, time.Now())
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

func (p *Pool) update(w *worker, info *relayv1.DescribeResponse, err error, now time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if w.retired {
		return
	}
	before := p.state(w, now)
	var prior string
	if w.generation != nil {
		prior = w.generation.id
	}
	w.observed = now
	switch {
	case err != nil:
		w.state = "unreachable"
	case info.GetInstanceId() == "" || info.GetSlots() < 1 || info.GetSlots() > 32 ||
		info.GetMaxBatchSize() < 1 || info.GetMaxBatchSize() > 32:
		w.state = "incompatible"
	default:
		if prior != info.GetInstanceId() {
			w.generation = &instance{id: info.GetInstanceId()}
		}
		i := w.generation
		i.key = batcher.Key{Model: info.GetModel(), Version: info.GetVersion(), Schema: info.GetSchemaRevision(), Width: info.GetInputWidth()}
		i.slots, i.maxBatch = int(info.GetSlots()), int(info.GetMaxBatchSize())
		if w.target.Key != (batcher.Key{}) && i.key != w.target.Key {
			w.state = "incompatible"
			break
		}
		switch info.GetReadiness() {
		case relayv1.DescribeResponse_READY:
			w.state = "ready"
			if !i.quarantineUntil.IsZero() && !now.Before(i.quarantineUntil) {
				// A successful readiness probe permits re-entry after cooldown.
				i.quarantineUntil = time.Time{}
				i.failures = 0
			}
		case relayv1.DescribeResponse_WARMING:
			w.state = "warming"
		case relayv1.DescribeResponse_DRAINING:
			w.state = "draining"
		case relayv1.DescribeResponse_FAILED:
			w.state = "failed"
		default:
			w.state = "incompatible"
		}
	}
	after := p.state(w, now)
	var current string
	if w.generation != nil {
		current = w.generation.id
	}
	if before != after || prior != current {
		p.log.Info("worker_state", "worker", w.Name, "instance", current, "from", before, "state", after)
	}
	p.notify()
}

func (p *Pool) state(w *worker, now time.Time) string {
	if !w.observed.IsZero() && now.Sub(w.observed) > p.cfg.StaleAfter {
		return "stale"
	}
	if w.state == "ready" && !w.generation.quarantineUntil.IsZero() {
		return "quarantined"
	}
	return w.state
}

func (p *Pool) notify() {
	close(p.changed)
	p.changed = make(chan struct{})
}

func (p *Pool) Ready(key batcher.Key) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	now := time.Now()
	for _, w := range p.workers {
		if p.state(w, now) == "ready" && w.generation.key == key {
			return true
		}
	}
	return false
}

func (p *Pool) Snapshot() []State {
	p.mu.Lock()
	defer p.mu.Unlock()
	now := time.Now()
	states := make([]State, 0, len(p.workers))
	for _, w := range p.workers {
		state := State{Name: w.Name, Status: p.state(w, now)}
		if i := w.generation; i != nil {
			state.Slots, state.Batches, state.Items = i.slots, i.batches, i.items
		}
		states = append(states, state)
	}
	return states
}

type Reservation struct {
	Name     string
	Instance string
	Client   relayv1.InferenceClient
	At       time.Time
	release  func(error)
}

func (r *Reservation) Release(err error) { r.release(err) }

// Acquire waits through temporary saturation only until waitUntil. An empty
// waitUntil selects immediately, which is required for retry attempts.
func (p *Pool) Acquire(ctx context.Context, key batcher.Key, items int, exclude string, waitUntil time.Time) (*Reservation, error) {
	for {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		p.mu.Lock()
		route, err := p.reserve(key, items, exclude, time.Now())
		changed := p.changed
		p.mu.Unlock()
		if err != ErrSaturated || !time.Now().Before(waitUntil) {
			return route, err
		}
		timer := time.NewTimer(time.Until(waitUntil))
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil, ctx.Err()
		case <-timer.C:
			return nil, ErrSaturated
		case <-changed:
			timer.Stop()
		}
	}
}

func (p *Pool) reserve(key batcher.Key, items int, exclude string, now time.Time) (*Reservation, error) {
	index, load := -1, 0
	compatible := false
	for offset := range p.workers {
		candidate := (p.cursor + offset) % len(p.workers)
		w := p.workers[candidate]
		if w.Name == exclude || p.state(w, now) != "ready" {
			continue
		}
		i := w.generation
		if i.key != key || items > i.maxBatch {
			continue
		}
		compatible = true
		if i.batches >= i.slots {
			continue
		}
		if index == -1 || i.items < load {
			index, load = candidate, i.items
		}
		if p.cfg.Policy == RoundRobin || load == 0 {
			break
		}
	}
	if index < 0 {
		if compatible {
			return nil, ErrSaturated
		}
		return nil, status.Error(codes.Unavailable, "no ready compatible replica")
	}
	p.cursor = (index + 1) % len(p.workers)
	w := p.workers[index]
	i := w.generation
	w.active++
	i.batches++
	i.items += items
	var once sync.Once
	return &Reservation{Name: w.Name, Instance: i.id, Client: w.Client, At: now, release: func(err error) {
		once.Do(func() { p.release(w, i, items, err) })
	}}, nil
}

func (p *Pool) release(w *worker, i *instance, items int, err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	w.active--
	i.batches--
	i.items -= items
	if w.retired && w.active == 0 {
		p.closeWorker(w)
	}
	if !w.retired && i == w.generation && i.quarantineUntil.IsZero() {
		switch status.Code(err) {
		case codes.OK:
			i.failures = 0
		case codes.Unavailable:
			i.failures++
			if i.failures >= p.cfg.FailureThreshold {
				i.quarantineUntil = time.Now().Add(p.cfg.Cooldown)
				p.log.Info("worker_state", "worker", w.Name, "instance", i.id, "state", "quarantined")
			}
		}
	}
	p.notify()
}
