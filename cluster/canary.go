package cluster

import (
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"hash/fnv"
	"time"
)

// Each request gets one server-generated ID. EndpointSlice changes never renew
// the lease on the ConfigMap that authorized candidate traffic.
const canaryTTL = 6 * time.Second
const weightTotal = 10000

func (r Route) candidateRoute() Route {
	r.Version, r.Candidate, r.CandidateBPS = r.Candidate, "", 0
	return r
}
func (r Route) validWeights() bool {
	if r.Candidate == "" {
		return r.CandidateBPS == 0
	}
	return r.Candidate != r.Version && r.candidateRoute().Valid() && r.CandidateBPS > 0 && r.CandidateBPS < weightTotal
}
func (d *Discovery) Assign(model, id string) (batcher.Key, int64, bool) {
	d.mu.RLock()
	defer d.mu.RUnlock()
	r, ok := d.routes[model]
	if !ok || time.Since(d.synced) > freshness {
		return batcher.Key{}, 0, false
	}
	if r.CandidateBPS > 0 && time.Since(d.routeRead) <= canaryTTL {
		h := fnv.New32a()
		_, _ = h.Write([]byte(id))
		if int(h.Sum32()%weightTotal) < r.CandidateBPS {
			return r.candidateRoute().Key(), r.Revision, true
		}
	}
	return r.Key(), r.Revision, true
}
