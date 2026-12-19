package batcher

import (
	"context"
	"testing"
	"testing/synctest"
	"time"
)

func TestLoadSeparatesPendingAndActiveAcrossVersions(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		cfg := settings()
		cfg.DynamicKeys, cfg.Keys, cfg.MaxItems = true, nil, 1
		release := make(chan struct{})
		s := setup(t, cfg, func(ctx context.Context, _ Key, items []Item) ([]Result, error) {
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-release:
			}
			return replies(items), nil
		}, nil)
		defer s.Close()
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		a := send(s, ctx, first, "active")
		b := send(s, ctx, second, "pending")
		time.Sleep(2 * time.Millisecond)
		load := s.Load(time.Now())
		if load[first] != (ModelLoad{Active: 1}) || load[second] != (ModelLoad{Queued: 1, Oldest: 2 * time.Millisecond}) {
			t.Fatalf("did not distinguish pending and active model versions: %+v", load)
		}
		skip, stop := context.WithCancel(ctx)
		c := send(s, skip, wider, "canceled")
		stop()
		synctest.Wait()
		if _, found := s.Load(time.Now())[wider]; found || get(t, c).Err != context.Canceled {
			t.Fatal("canceled request inflated scaling pressure")
		}
		close(release)
		synctest.Wait()
		if get(t, a).Err != nil || get(t, b).Err != nil || len(s.Load(time.Now())) != 0 {
			t.Fatal("completed work inflated scaling pressure")
		}
	})
}
