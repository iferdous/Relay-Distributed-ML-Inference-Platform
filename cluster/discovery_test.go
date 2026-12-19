package cluster

import (
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	discoveryv1 "k8s.io/api/discovery/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
)

func pointer[T any](value T) *T { return &value }

func TestSelectTargets(t *testing.T) {
	r := Route{Model: "embedding", Version: "v1", Schema: 1, Width: 128, Revision: 1}
	makeEndpoint := func(name, ip string, ready, terminating *bool) discoveryv1.Endpoint {
		return discoveryv1.Endpoint{
			Addresses: []string{ip}, TargetRef: &corev1.ObjectReference{Name: name, UID: types.UID(name), Kind: "Pod"},
			Conditions: discoveryv1.EndpointConditions{Ready: ready, Terminating: terminating},
		}
	}
	ready := makeEndpoint("ok", "10.42.1.42", pointer(true), nil)
	dead := makeEndpoint("dead", "10.42.1.43", pointer(true), pointer(true))
	starting := makeEndpoint("warming", "10.42.1.44", pointer(false), nil)
	stale := makeEndpoint("unknown", "10.42.1.45", nil, nil)
	unserved := makeEndpoint("unserved", "10.42.1.46", pointer(true), nil)
	unserved.Conditions.Serving = pointer(false)
	slice := &discoveryv1.EndpointSlice{
		ObjectMeta:  metav1.ObjectMeta{Labels: map[string]string{discoveryv1.LabelServiceName: r.Service()}},
		AddressType: discoveryv1.AddressTypeIPv4, Ports: []discoveryv1.EndpointPort{{Name: pointer("grpc"), Port: pointer(int32(WorkerPort))}},
		Endpoints: []discoveryv1.Endpoint{ready, dead, starting, stale, unserved},
	}
	targets := selectTargets(map[string]Route{r.Service(): r}, map[string]*discoveryv1.EndpointSlice{"x": slice, "duplicate": slice})
	if len(targets) != 1 || targets[0].Name != "ok/ok" || targets[0].Address != "10.42.1.42:50051" || targets[0].Key != r.Key() {
		t.Fatalf("unexpected target set: %+v", targets)
	}
}

func TestExpiredSnapshotDoesNotResolve(t *testing.T) {
	r := Route{Model: "sentiment", Version: "v1", Schema: 1, Width: 128, Revision: 1}
	d := &Discovery{routes: map[string]Route{r.Model: r}, synced: time.Now().Add(-freshness - time.Second)}
	if _, ok := d.Resolve(r.Model); ok || len(d.Keys()) != 0 {
		t.Fatal("resolved a stale snapshot")
	}
	d.synced = time.Now()
	if key, ok := d.Resolve(r.Model); !ok || key != r.Key() {
		t.Fatal("did not resolve a fresh snapshot")
	}
}
