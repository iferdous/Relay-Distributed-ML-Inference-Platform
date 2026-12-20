package cluster

import (
	"fmt"
	"testing"
	"time"
)

func TestPinnedWeightedLease(t *testing.T) {
	r := Route{Model: "embedding", Version: "v1", Schema: 1, Width: 128, Revision: 7, Candidate: "v3", CandidateBPS: 2500}
	d := Discovery{routes: map[string]Route{"embedding": r}, synced: time.Now(), routeRead: time.Now()}
	n := 0
	for i := range 10000 {
		id := fmt.Sprint(i)
		k, rev, ok := d.Assign("embedding", id)
		again, _, _ := d.Assign("embedding", id)
		if !ok || rev != 7 || again != k {
			t.Fatal("unstable assignment")
		}
		if k.Version == "v3" {
			n++
		}
	}
	if n < 2200 || n > 2800 {
		t.Fatal(n)
	}
	d.routeRead = time.Now().Add(-canaryTTL - time.Millisecond)
	for i := range 100 {
		if k, _, ok := d.Assign("embedding", fmt.Sprint(i)); !ok || k.Version != "v1" {
			t.Fatal(k)
		}
	}
	for _, bad := range []Route{{Candidate: "v1", Version: "v1", CandidateBPS: 1}, {CandidateBPS: 3}, {Candidate: "v2", CandidateBPS: 10000}} {
		if bad.validWeights() {
			t.Fatal(bad)
		}
	}
}
