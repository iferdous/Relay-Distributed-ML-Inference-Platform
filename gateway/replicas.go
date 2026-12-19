package gateway

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const (
	retryReserve = 80 * time.Millisecond
	replicaWait  = 25 * time.Millisecond
)

// One retry costs ten credits. Each first attempt earns one credit, with a
// burst ceiling of two retries. Only successful reservations can spend credit.
type retryBudget struct {
	mu      sync.Mutex
	credits int
}

func (b *retryBudget) earn() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.credits < 20 {
		b.credits++
	}
}

func (b *retryBudget) spend() bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.credits < 10 {
		return false
	}
	b.credits -= 10
	return true
}

func (g *Gateway) dispatch(ctx context.Context, key batcher.Key, items []batcher.Item) ([]batcher.Result, error) {
	pool := g.cfg.Replicas
	if pool == nil {
		return g.issue(ctx, key, items, g.client)
	}
	waitUntil := time.Now().Add(replicaWait)
	for _, item := range items {
		if item.QueueUntil.Before(waitUntil) {
			waitUntil = item.QueueUntil
		}
	}
	route, err := pool.Acquire(ctx, key, len(items), "", waitUntil)
	if err != nil {
		if errors.Is(err, routing.ErrSaturated) {
			g.routing.refusals.WithLabelValues("saturated").Inc()
			return nil, batcher.ErrQueueFull
		}
		if status.Code(err) == codes.Unavailable {
			g.routing.refusals.WithLabelValues("no_ready_replica").Inc()
		}
		return nil, err
	}
	g.retry.earn()
	results, err := g.attempt(ctx, key, items, route, 1)
	if status.Code(err) != codes.Unavailable {
		return results, err
	}
	return g.retryUnavailable(ctx, key, items, route.Name, err)
}

func (g *Gateway) retryUnavailable(ctx context.Context, key batcher.Key, items []batcher.Item, exclude string, original error) ([]batcher.Result, error) {
	now := time.Now()
	deadline, ok := ctx.Deadline()
	if !ok || ctx.Err() != nil || deadline.Sub(now) < retryReserve {
		g.routing.retryDecisions.WithLabelValues("deadline").Inc()
		return nil, original
	}
	retry := make([]batcher.Item, 0, len(items))
	skipped := make([]batcher.Result, 0)
	for _, item := range items {
		if item.Context != nil {
			if err := item.Context.Err(); err != nil {
				skipped = append(skipped, batcher.Result{ID: item.ID, Err: err})
				continue
			}
			if limit, exists := item.Context.Deadline(); exists {
				if limit.Sub(now) < retryReserve {
					skipped = append(skipped, batcher.Result{ID: item.ID, Err: original})
					continue
				}
				if limit.Before(deadline) {
					deadline = limit
				}
			}
		}
		retry = append(retry, item)
	}
	if len(retry) == 0 {
		g.routing.retryDecisions.WithLabelValues("no_live_items").Inc()
		return skipped, nil
	}
	call, cancel := context.WithDeadline(ctx, deadline)
	defer cancel()
	// Shared retries can finish for callers still waiting. If all cancel, stop
	// the RPC so a dead batch cannot retain a replica reservation.
	var live atomic.Int32
	live.Store(int32(len(retry)))
	for _, item := range retry {
		if item.Context != nil {
			stop := context.AfterFunc(item.Context, func() {
				if live.Add(-1) == 0 {
					cancel()
				}
			})
			defer stop()
		}
	}
	route, err := g.cfg.Replicas.Acquire(call, key, len(retry), exclude, time.Time{})
	if err != nil {
		g.routing.retryDecisions.WithLabelValues("no_alternate").Inc()
		return nil, original
	}
	if call.Err() != nil || time.Until(deadline) < retryReserve {
		route.Release(context.Canceled)
		g.routing.retryDecisions.WithLabelValues("deadline").Inc()
		return nil, original
	}
	if !g.retry.spend() {
		route.Release(context.Canceled)
		g.routing.retryDecisions.WithLabelValues("budget").Inc()
		return nil, original
	}
	g.routing.retryDecisions.WithLabelValues("issued").Inc()
	results, err := g.attempt(call, key, retry, route, 2)
	if err != nil {
		for _, item := range retry {
			results = append(results, batcher.Result{ID: item.ID, Err: err})
		}
	}
	return append(results, skipped...), nil
}

func (g *Gateway) attempt(ctx context.Context, key batcher.Key, items []batcher.Item, route *routing.Reservation, number int) (results []batcher.Result, err error) {
	defer func() { route.Release(err) }()
	start := time.Now()
	results, err = g.issue(ctx, key, items, route.Client)
	code := status.Code(err).String()
	label := route.Name
	if g.cfg.Catalog != nil {
		label = key.Model
	}
	g.routing.observe(label, number, code, len(items), time.Since(start))
	if g.cfg.LogAttempts {
		ids := make([]string, 0, len(items))
		for _, item := range items {
			ids = append(ids, item.ID)
		}
		g.logger.Info("worker_attempt", "worker", route.Name, "instance", route.Instance,
			"assigned_at", route.At, "attempt", number, "request_ids", ids, "result", code)
	}
	return results, err
}
