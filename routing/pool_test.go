package routing

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

var key = batcher.Key{Model: "sentiment", Version: "v1", Schema: 1, Width: 128}

func ready(id string) *relayv1.DescribeResponse {
	return &relayv1.DescribeResponse{InstanceId: id, Readiness: relayv1.DescribeResponse_READY,
		Model: key.Model, Version: key.Version, SchemaRevision: key.Schema, InputWidth: key.Width,
		Slots: 2, MaxBatchSize: 4}
}

func testPool(policy string) *Pool {
	p := &Pool{cfg: Config{Policy: policy, StaleAfter: time.Second, FailureThreshold: 2, Cooldown: time.Second},
		workers: []*worker{{Endpoint: Endpoint{Name: "a"}}, {Endpoint: Endpoint{Name: "b"}}},
		changed: make(chan struct{}), log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	for _, w := range p.workers {
		p.update(w, ready(w.Name), nil, time.Now())
	}
	return p
}

func take(t *testing.T, p *Pool, n int, exclude, expected string) *Reservation {
	t.Helper()
	r, err := p.Acquire(context.Background(), key, n, exclude, time.Time{})
	if err != nil {
		t.Fatal(err)
	}
	if r.Name != expected {
		t.Fatalf("picked %s, want %s", r.Name, expected)
	}
	return r
}

func TestPoliciesRespectOutstandingItemsAndRotateTies(t *testing.T) {
	for _, policy := range []string{RoundRobin, LeastOutstanding} {
		t.Run(policy, func(t *testing.T) {
			p := testPool(policy)
			a := take(t, p, 4, "", "a")
			b := take(t, p, 1, "", "b")
			want := "a"
			if policy == LeastOutstanding {
				want = "b"
			}
			third := take(t, p, 1, "", want)
			third.Release(nil)
			a.Release(nil)
			a.Release(nil)
			b.Release(nil)
			for _, s := range p.Snapshot() {
				if s.Batches != 0 || s.Items != 0 {
					t.Fatalf("reservation leaked: %+v", s)
				}
			}
		})
	}
}

func TestEligibilityAndGenerationReplacement(t *testing.T) {
	p := testPool(RoundRobin)
	a := take(t, p, 1, "b", "a")
	restarted := ready("new-a")
	p.update(p.workers[0], restarted, nil, time.Now())
	next := take(t, p, 1, "b", "a")
	a.Release(status.Error(codes.Unavailable, "old transport lost"))
	if next.Instance != "new-a" || p.Snapshot()[0].Items != 1 {
		t.Fatal("old release affected the replacement")
	}
	next.Release(nil)
	restarted.Readiness = relayv1.DescribeResponse_DRAINING
	p.update(p.workers[0], restarted, nil, time.Now())
	incompatible := ready("b")
	incompatible.InputWidth = 256
	p.update(p.workers[1], incompatible, nil, time.Now())
	if p.Ready(key) {
		t.Fatal("draining or incompatible worker qualified")
	}
	if _, err := p.Acquire(context.Background(), key, 1, "", time.Time{}); status.Code(err) != codes.Unavailable {
		t.Fatalf("expected unavailable, got %v", err)
	}
	p.update(p.workers[0], ready("new-a"), nil, time.Now().Add(-2*time.Second))
	if p.Ready(key) {
		t.Fatal("a stale readiness observation qualified")
	}
}

func TestSaturationWaitRespectsCapacityAndDeadline(t *testing.T) {
	p := testPool(LeastOutstanding)
	a := take(t, p, 4, "b", "a")
	b := take(t, p, 4, "b", "a")
	if _, err := p.Acquire(context.Background(), key, 4, "b", time.Time{}); !errors.Is(err, ErrSaturated) {
		t.Fatalf("expected saturation, got %v", err)
	}
	if _, err := p.Acquire(context.Background(), key, 5, "", time.Time{}); status.Code(err) != codes.Unavailable {
		t.Fatalf("expected incompatible batch size, got %v", err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Millisecond)
	defer cancel()
	if _, err := p.Acquire(ctx, key, 4, "b", time.Now().Add(time.Second)); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("wait exceeded caller deadline: %v", err)
	}
	a.Release(nil)
	take(t, p, 4, "b", "a").Release(nil)
	b.Release(nil)
}

func TestQuarantineNeedsRepeatedFailuresAndSuccessfulReentryProbe(t *testing.T) {
	p := testPool(RoundRobin)
	err := status.Error(codes.Unavailable, "lost")
	take(t, p, 1, "b", "a").Release(err)
	take(t, p, 1, "b", "a").Release(err)
	if p.Snapshot()[0].Status != "quarantined" {
		t.Fatal("replica stayed eligible")
	}
	take(t, p, 1, "", "b").Release(nil)
	p.update(p.workers[0], ready("a"), nil, time.Now())
	if p.Snapshot()[0].Status != "quarantined" {
		t.Fatal("replica reentered before cooldown")
	}
	// Advance the probe clock without sleeping.
	p.update(p.workers[0], ready("a"), nil, time.Now().Add(2*time.Second))
	take(t, p, 1, "b", "a").Release(nil)
}
