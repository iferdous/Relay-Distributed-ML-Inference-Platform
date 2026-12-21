package registry

import (
	"errors"
	"math"
	"slices"
	"time"
)

// Samples are trusted operator observations of the public API, including
// assigned version on non-200 responses. Missing coverage cannot pass a gate.
type CanarySample struct {
	ID       string
	Gateway  string
	Revision int64
	Assigned string
	Served   string
	Status   int
	Correct  bool
	Millis   float64
	At       time.Time
}
type Arm struct {
	N   int
	OK  int
	P95 float64
}
type Decision struct {
	State, Reason     string
	Stable, Candidate Arm
}

func evaluate(samples []CanarySample, rev int64, stable, candidate string, opened, now time.Time) (Decision, error) {
	d := Decision{State: "held", Reason: "insufficient samples or telemetry"}
	if len(samples) > 4096 {
		return d, errors.New("observation exceeds sample limit")
	}
	seen := map[string]bool{}
	gateways := map[string]time.Time{}
	var durations [2][]float64
	var earliest, latest time.Time
	for _, s := range samples {
		if s.Revision != rev || s.ID == "" || seen[s.ID] || s.Gateway == "" || s.At.Before(opened) || s.At.After(now.Add(time.Second)) || s.Millis < 0 || math.IsInf(s.Millis, 0) || math.IsNaN(s.Millis) || (s.Assigned != stable && s.Assigned != candidate) {
			return d, errors.New("invalid observation identity, revision or time")
		}
		seen[s.ID] = true
		if s.At.After(gateways[s.Gateway]) {
			gateways[s.Gateway] = s.At
		}
		if earliest.IsZero() || s.At.Before(earliest) {
			earliest = s.At
		}
		if s.At.After(latest) {
			latest = s.At
		}
		i := 0
		arm := &d.Stable
		if s.Assigned == candidate {
			i = 1
			arm = &d.Candidate
		}
		arm.N++
		if s.Status == 200 && s.Correct && s.Served == s.Assigned {
			arm.OK++
		}
		durations[i] = append(durations[i], s.Millis)
	}
	for i, a := range []*Arm{&d.Stable, &d.Candidate} {
		if a.N > 0 {
			slices.Sort(durations[i])
			a.P95 = durations[i][int(math.Ceil(.95*float64(a.N)))-1]
		}
	}
	if now.Sub(opened) > 10*time.Minute {
		d.Reason = "observation window expired"
		return d, nil
	}
	if len(gateways) != 2 {
		return d, nil
	}
	for _, at := range gateways {
		if now.Sub(at) > 10*time.Second {
			return d, nil
		}
	}
	if d.Stable.N >= 10 && d.Stable.OK*100 >= 99*d.Stable.N && d.Stable.P95 <= 250 && d.Candidate.N >= 5 && (d.Candidate.N-d.Candidate.OK)*100 >= 80*d.Candidate.N {
		d.State = "rolled_back"
		d.Reason = "candidate-specific severe failures"
		return d, nil
	}
	if latest.Sub(earliest) < 30*time.Second || d.Stable.N < 60 || d.Candidate.N < 20 {
		return d, nil
	}
	if d.Stable.OK*100 < 99*d.Stable.N || d.Stable.P95 > 250 {
		d.Reason = "stable control unhealthy"
		return d, nil
	}
	if d.Candidate.OK*100 < 99*d.Candidate.N || d.Candidate.P95 > 250 || d.Candidate.P95 > d.Stable.P95+100 {
		d.State = "rolled_back"
		d.Reason = "candidate release gate failed"
		return d, nil
	}
	d.State = "promoted"
	d.Reason = "paired success and latency gates passed"
	return d, nil
}
