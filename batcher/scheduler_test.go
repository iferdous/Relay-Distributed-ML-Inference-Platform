package batcher

import (
	"context"
	"errors"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"
)

var first = Key{"sentiment", "v1", 1, 128}
var second = Key{"sentiment", "v2", 1, 128}
var wider = Key{"sentiment", "v1", 1, 256}

func settings() Config {
	return Config{
		Keys: []Key{first, second, wider}, MaxItems: 3, Slots: 1,
		QueueItems: 6, PerKeyItems: 3, QueueBytes: 128, PerKeyBytes: 64,
		Formation: 10 * time.Millisecond, QueueWait: 80 * time.Millisecond,
		RPCLimit: 200 * time.Millisecond, DeadlineReserve: 2 * time.Millisecond,
	}
}

func replies(items []Item) []Result {
	results := make([]Result, len(items))
	for i, item := range items {
		results[len(items)-i-1] = Result{ID: item.ID, Label: item.Text}
	}
	return results
}

func setup(t *testing.T, cfg Config, run RunBatch, observer func(Dispatch)) *Scheduler {
	t.Helper()
	s, err := New(cfg, run, observer)
	if err != nil {
		t.Fatal(err)
	}
	return s
}

func send(s *Scheduler, ctx context.Context, key Key, id string) <-chan Result {
	result := make(chan Result, 1)
	go func() { result <- s.Submit(ctx, key, Item{ID: id, Text: id}, nil) }()
	synctest.Wait()
	return result
}

func get(t *testing.T, result <-chan Result) Result {
	t.Helper()
	select {
	case value := <-result:
		return value
	default:
		t.Fatal("expected a completed request")
		return Result{}
	}
}

func TestFullBatchFlushesImmediatelyAndMapsReorderedResults(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		seen := make(chan Dispatch, 1)
		s := setup(t, settings(), func(_ context.Context, key Key, items []Item) ([]Result, error) {
			if key != first || len(items) != 3 {
				t.Errorf("received %v items for %v", items, key)
			}
			return replies(items), nil
		}, func(d Dispatch) { seen <- d })
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		a := send(s, ctx, first, "a")
		b := send(s, ctx, first, "b")
		if len(seen) != 0 {
			t.Fatal("flushed before count or timer")
		}
		c := send(s, ctx, first, "c")
		for i, result := range []<-chan Result{a, b, c} {
			if got := get(t, result); got.ID != []string{"a", "b", "c"}[i] || got.Err != nil {
				t.Fatalf("incorrectly mapped: %+v", got)
			}
		}
		if d := <-seen; d.Reason != "full" || d.Items != 3 {
			t.Fatalf("unexpected dispatch: %+v", d)
		}
	})
}

func TestLateArrivalDoesNotExtendOldestTimer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		seen := make(chan Dispatch, 1)
		s := setup(t, settings(), func(_ context.Context, _ Key, items []Item) ([]Result, error) {
			return replies(items), nil
		}, func(d Dispatch) { seen <- d })
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		a := send(s, ctx, first, "a")
		time.Sleep(7 * time.Millisecond)
		b := send(s, ctx, first, "b")
		time.Sleep(3 * time.Millisecond)
		synctest.Wait()
		get(t, a)
		get(t, b)
		d := <-seen
		if d.Reason != "timer" || !slices.Equal(d.FormationWait, []time.Duration{10 * time.Millisecond, 3 * time.Millisecond}) ||
			!slices.Equal(d.CapacityWait, []time.Duration{0, 0}) {
			t.Fatalf("timer or wait accounting changed: %+v", d)
		}
	})
}

func TestIndependentDeadlinesAndCancellationAfterDispatch(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		cfg.MaxItems = 2
		workerRelease := make(chan struct{})
		rpcDeadline := make(chan time.Time, 1)
		s := setup(t, cfg, func(ctx context.Context, _ Key, items []Item) ([]Result, error) {
			deadline, _ := ctx.Deadline()
			rpcDeadline <- deadline
			select {
			case <-workerRelease:
				return replies(items), nil
			case <-ctx.Done():
				return nil, ctx.Err()
			}
		}, nil)
		defer s.Close()
		early, cancelEarly := context.WithTimeout(t.Context(), 20*time.Millisecond)
		defer cancelEarly()
		late, cancelLate := context.WithTimeout(t.Context(), 100*time.Millisecond)
		defer cancelLate()
		short := send(s, early, first, "short")
		long := send(s, late, first, "long")
		longUntil, _ := late.Deadline()
		if got := <-rpcDeadline; got != longUntil {
			t.Fatalf("shared deadline %v, want %v", got, longUntil)
		}
		time.Sleep(20 * time.Millisecond)
		synctest.Wait()
		if got := get(t, short); !errors.Is(got.Err, context.DeadlineExceeded) {
			t.Fatalf("short caller: %+v", got)
		}
		if len(long) != 0 || s.Stats().ActiveBatches != 1 {
			t.Fatal("short deadline released the shared reservation prematurely")
		}
		close(workerRelease)
		synctest.Wait()
		if got := get(t, long); got.ID != "long" || got.Err != nil {
			t.Fatalf("surviving caller: %+v", got)
		}
		if s.Stats() != (Snapshot{}) {
			t.Fatalf("remaining accounting: %+v", s.Stats())
		}
	})
}

func TestFairKeysBoundsAndQueuedCancellation(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		cfg.MaxItems = 1
		cfg.PerKeyItems = 2
		cfg.QueueItems = 3
		gate := make(chan struct{})
		keys := make(chan Key, 4)
		s := setup(t, cfg, func(_ context.Context, key Key, items []Item) ([]Result, error) {
			keys <- key
			if items[0].ID == "occupy" {
				<-gate
			}
			return replies(items), nil
		}, nil)
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		occupied := send(s, ctx, first, "occupy")
		gotFirst := <-keys
		a := send(s, ctx, first, "a")
		canceled, cancelQueued := context.WithCancel(ctx)
		b := send(s, canceled, first, "b")
		c := send(s, ctx, second, "c")
		if got := s.Submit(ctx, first, Item{ID: "refused", Text: "full"}, nil); !errors.Is(got.Err, ErrQueueFull) {
			t.Fatalf("unbounded item count: %+v", got)
		}
		cancelQueued()
		synctest.Wait()
		if got := get(t, b); !errors.Is(got.Err, context.Canceled) {
			t.Fatalf("queued cancellation: %+v", got)
		}
		if got := s.Submit(ctx, wider, Item{ID: "wide", Text: strings.Repeat("x", 65)}, nil); !errors.Is(got.Err, ErrQueueFull) {
			t.Fatalf("unbounded per-key bytes: %+v", got)
		}
		d := send(s, ctx, wider, "d")
		if got := s.Stats(); got.QueuedItems != 3 || got.ActiveKeys != 3 || got.ActiveBatches != 1 {
			t.Fatalf("accounting after canceled request: %+v", got)
		}
		close(gate)
		synctest.Wait()
		if visited := []Key{gotFirst, <-keys, <-keys, <-keys}; !slices.Equal(visited, []Key{first, second, wider, first}) {
			t.Fatalf("keys not isolated and fairly ordered: %v", visited)
		}
		for _, result := range []<-chan Result{occupied, a, c, d} {
			if got := get(t, result); got.Err != nil {
				t.Fatalf("failed a surviving request: %+v", got)
			}
		}
		if s.Stats() != (Snapshot{}) {
			t.Fatalf("leaked queue or slot: %+v", s.Stats())
		}
	})
}

func TestQueueAgeAndShutdownReleasePendingWork(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		cfg.MaxItems = 1
		s := setup(t, cfg, func(ctx context.Context, _ Key, _ []Item) ([]Result, error) {
			<-ctx.Done()
			return nil, ctx.Err()
		}, nil)
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		active := send(s, ctx, first, "active")
		old := send(s, ctx, first, "old")
		time.Sleep(cfg.QueueWait)
		synctest.Wait()
		if got := get(t, old); !errors.Is(got.Err, ErrQueueWait) {
			t.Fatalf("queue age not enforced: %+v", got)
		}
		pending := send(s, ctx, first, "pending")
		s.Close()
		synctest.Wait()
		if got := get(t, active); !errors.Is(got.Err, context.Canceled) {
			t.Fatalf("active shutdown: %+v", got)
		}
		if got := get(t, pending); !errors.Is(got.Err, ErrClosed) {
			t.Fatalf("pending shutdown: %+v", got)
		}
		if s.Stats() != (Snapshot{}) {
			t.Fatalf("leaked work: %+v", s.Stats())
		}
	})
}

func TestMalformedWorkerResultsFailClosed(t *testing.T) {
	items := []Item{{ID: "a"}, {ID: "b"}}
	for _, results := range [][]Result{
		{{ID: "a"}}, {{ID: "a"}, {ID: "a"}}, {{ID: "a"}, {ID: "foreign"}},
	} {
		if _, err := match(items, results); !errors.Is(err, ErrProtocol) {
			t.Fatalf("accepted malformed output: %v", results)
		}
	}
}

func TestDeadlineTriggerProtectsShortBudget(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		dispatch := make(chan Dispatch, 1)
		s := setup(t, settings(), func(_ context.Context, _ Key, items []Item) ([]Result, error) {
			return replies(items), nil
		}, func(value Dispatch) { dispatch <- value })
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), 6*time.Millisecond)
		defer cancel()
		result := send(s, ctx, first, "deadline")
		if got := get(t, result); got.Err != nil {
			t.Fatalf("short budget: %+v", got)
		}
		if got := <-dispatch; got.Reason != "deadline" || got.FormationWait[0] != 0 {
			t.Fatalf("expected immediate deadline flush: %+v", got)
		}
	})
}

func TestCanceledReservationIsFilteredBeforeWireDispatch(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
		defer cancel()
		dead, stop := context.WithTimeout(t.Context(), time.Second)
		stop()
		deadline, _ := ctx.Deadline()
		canceledDeadline, _ := dead.Deadline()
		dropped := &pending{context: dead, deadline: canceledDeadline, item: Item{ID: "canceled"}, result: make(chan Result, 1)}
		live := &pending{context: ctx, deadline: deadline, item: Item{ID: "live"}, result: make(chan Result, 1)}
		s := setup(t, cfg, func(call context.Context, _ Key, items []Item) ([]Result, error) {
			got, _ := call.Deadline()
			if len(items) != 1 || items[0].ID != "live" || got != deadline {
				t.Errorf("canceled item affected the shared RPC: %v, %v", items, got)
			}
			return replies(items), nil
		}, nil)
		defer s.Close()
		s.mu.Lock()
		s.active++
		s.mu.Unlock()
		s.work.Add(1)
		s.execute(&group{key: first, requests: []*pending{dropped, live},
			dispatch: Dispatch{Items: 2, FormationWait: make([]time.Duration, 2), CapacityWait: make([]time.Duration, 2)}})
		if got := get(t, dropped.result); !errors.Is(got.Err, context.Canceled) {
			t.Fatalf("canceled result: %+v", got)
		}
		if got := get(t, live.result); got.ID != "live" || got.Err != nil {
			t.Fatalf("live result: %+v", got)
		}
	})
}

func TestLatencyBudgetShrinksAFullBatch(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		cfg.LatencyTarget = 125 * time.Millisecond
		cfg.ItemEstimate = 60 * time.Millisecond
		seen := make(chan Dispatch, 2)
		s := setup(t, cfg, func(_ context.Context, _ Key, items []Item) ([]Result, error) {
			return replies(items), nil
		}, func(d Dispatch) { seen <- d })
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), 400*time.Millisecond)
		defer cancel()
		a := send(s, ctx, first, "first")
		b := send(s, ctx, first, "second")
		c := send(s, ctx, first, "third")
		if d := <-seen; !d.BudgetLimited || d.Items != 2 {
			t.Fatalf("expected a two-item feasible prefix: %+v", d)
		}
		get(t, a)
		get(t, b)
		if len(c) != 0 {
			t.Fatal("unselected suffix was completed with the prefix")
		}
		time.Sleep(cfg.Formation)
		synctest.Wait()
		if got := get(t, c); got.ID != "third" {
			t.Fatalf("queued suffix: %+v", got)
		}
	})
}
