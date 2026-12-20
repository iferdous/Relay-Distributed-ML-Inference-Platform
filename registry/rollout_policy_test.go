package registry

import (
	"fmt"
	"testing"
	"time"
)

func TestPairedDecisions(t *testing.T) {
	now := time.Now()
	start := now.Add(-40 * time.Second)
	samples := []CanarySample{}
	for i := range 100 {
		v := "v1"
		if i%4 == 0 {
			v = "v3"
		}
		samples = append(samples, CanarySample{ID: fmt.Sprint(i), Gateway: fmt.Sprint(i % 2), Assigned: v, Served: v, Revision: 3, At: start.Add(time.Duration(i) * 400 * time.Millisecond), Millis: 70, Status: 200, Correct: true})
	}
	check := func(want string) {
		t.Helper()
		d, e := evaluate(samples, 3, "v1", "v3", start, now)
		if e != nil || d.State != want {
			t.Fatal(d, e)
		}
	}
	check("promoted")
	for i := range samples {
		if samples[i].Assigned == "v3" {
			samples[i].Status = 503
		}
	}
	check("rolled_back")
	for i := range samples {
		samples[i].Status = 503
	}
	check("held")
	samples = samples[:3]
	check("held")
	samples[0].Revision = 2
	if _, e := evaluate(samples, 3, "v1", "v3", start, now); e == nil {
		t.Fatal("accepted obsolete samples")
	}
}
