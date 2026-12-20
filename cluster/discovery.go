// Package cluster connects the serving and registry planes to a namespaced Kubernetes API.
package cluster

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"regexp"
	"slices"
	"strconv"
	"sync"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
	"github.com/prometheus/client_golang/prometheus"
	discoveryv1 "k8s.io/api/discovery/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/selection"
	"k8s.io/apimachinery/pkg/watch"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
)

const SnapshotName = "relay-routing"
const WorkerPort = 50051

var versionName = regexp.MustCompile(`^v[1-9][0-9]{0,8}$`)

type Route struct {
	Model        string `json:"model"`
	Version      string `json:"version"`
	Schema       uint32 `json:"schema"`
	Width        uint32 `json:"width"`
	Revision     int64  `json:"revision"`
	Candidate    string `json:"candidate,omitempty"`
	CandidateBPS int    `json:"candidate_bps,omitempty"`
}

func (r Route) Key() batcher.Key {
	return batcher.Key{Model: r.Model, Version: r.Version, Schema: r.Schema, Width: r.Width}
}

func (r Route) Service() string { return "relay-" + r.Model + "-" + r.Version }

func (r Route) Valid() bool {
	return (r.Model == "sentiment" || r.Model == "embedding") && versionName.MatchString(r.Version) &&
		r.Schema == 1 && r.Width == 128
}

func Client() (kubernetes.Interface, error) {
	cfg, err := rest.InClusterConfig()
	if err != nil {
		return nil, err
	}
	return kubernetes.NewForConfig(cfg)
}

type Discovery struct {
	client    kubernetes.Interface
	namespace string
	pool      *routing.Pool
	dial      routing.DialTarget
	log       *slog.Logger

	mu        sync.RWMutex
	routes    map[string]Route
	synced    time.Time
	routeRead time.Time
}

const freshness = 20 * time.Second

func NewDiscovery(client kubernetes.Interface, namespace string, pool *routing.Pool, dial routing.DialTarget, log *slog.Logger) *Discovery {
	return &Discovery{client: client, namespace: namespace, pool: pool, dial: dial, log: log}
}

func (d *Discovery) Resolve(model string) (batcher.Key, bool) {
	d.mu.RLock()
	defer d.mu.RUnlock()
	route, ok := d.routes[model]
	return route.Key(), ok && time.Since(d.synced) <= freshness
}

func (d *Discovery) Keys() []batcher.Key {
	d.mu.RLock()
	defer d.mu.RUnlock()
	if time.Since(d.synced) > freshness {
		return nil
	}
	keys := make([]batcher.Key, 0, len(d.routes))
	for _, route := range d.routes {
		keys = append(keys, route.Key())
		if route.CandidateBPS > 0 {
			keys = append(keys, route.candidateRoute().Key())
		}
	}
	return keys
}

func (d *Discovery) Collectors() []prometheus.Collector {
	gauge := func(name, help string, get func(time.Duration, bool) float64) prometheus.Collector {
		return prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: name, Help: help}, func() float64 {
			d.mu.RLock()
			defer d.mu.RUnlock()
			return get(time.Since(d.synced), !d.synced.IsZero())
		})
	}
	collectors := []prometheus.Collector{
		gauge("relay_discovery_snapshot_age_seconds", "Time since the last accepted Kubernetes discovery snapshot.", func(age time.Duration, valid bool) float64 {
			if !valid {
				return -1
			}
			return age.Seconds()
		}),
		gauge("relay_discovery_snapshot_fresh", "Whether the Kubernetes discovery snapshot is inside its serving TTL.", func(age time.Duration, valid bool) float64 {
			if valid && age <= freshness {
				return 1
			}
			return 0
		}),
	}
	for _, model := range []string{"sentiment", "embedding"} {
		collectors = append(collectors, prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "relay_route_revision", Help: "Installed route revision.", ConstLabels: prometheus.Labels{"model": model}}, func() float64 { d.mu.RLock(); defer d.mu.RUnlock(); return float64(d.routes[model].Revision) }))
	}
	collectors = append(collectors, prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "relay_canary_route_fresh", Help: "Whether the route read is recent enough for candidate admission."}, func() float64 {
		d.mu.RLock()
		defer d.mu.RUnlock()
		if time.Since(d.routeRead) <= canaryTTL {
			return 1
		}
		return 0
	}))
	return collectors
}

func (d *Discovery) Run(ctx context.Context) {
	for ctx.Err() == nil {
		err := d.cycle(ctx)
		if err != nil && ctx.Err() == nil {
			d.log.Warn("discovery_refresh_failed", "error", err)
		}
		select {
		case <-ctx.Done():
		case <-time.After(750 * time.Millisecond):
		}
	}
}

func (d *Discovery) cycle(ctx context.Context) error {
	read, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	cm, err := d.client.CoreV1().ConfigMaps(d.namespace).Get(read, SnapshotName, metav1.GetOptions{})
	if err != nil {
		return err
	}
	readAt := time.Now()
	var routes []Route
	if err := json.Unmarshal([]byte(cm.Data["routes.json"]), &routes); err != nil {
		return err
	}
	if len(routes) > 2 {
		return errors.New("too many stable routes")
	}
	byService, byModel := make(map[string]Route), make(map[string]Route)
	var names []string
	for _, route := range routes {
		if !route.validWeights() || !route.Valid() || route.Revision < 1 || byModel[route.Model].Model != "" {
			return errors.New("invalid or duplicate stable route")
		}
		byService[route.Service()], byModel[route.Model] = route, route
		names = append(names, route.Service())
		if route.CandidateBPS > 0 {
			c := route.candidateRoute()
			byService[c.Service()] = c
			names = append(names, c.Service())
		}
	}
	state := make(map[string]*discoveryv1.EndpointSlice)
	apply := func() error {
		d.mu.Lock()
		defer d.mu.Unlock()
		for model, prior := range d.routes {
			next, ok := byModel[model]
			if !ok || next.Revision < prior.Revision || next.Revision == prior.Revision && next != prior {
				return errors.New("missing, obsolete or conflicting routing revision")
			}
		}
		if err := d.pool.Sync(selectTargets(byService, state), d.dial); err != nil {
			return err
		}
		d.routes, d.synced, d.routeRead = byModel, time.Now(), readAt
		return nil
	}
	if len(names) == 0 {
		return apply()
	}
	requirement, err := labels.NewRequirement(discoveryv1.LabelServiceName, selection.In, names)
	if err != nil {
		return err
	}
	selector := labels.NewSelector().Add(*requirement).String()
	api := d.client.DiscoveryV1().EndpointSlices(d.namespace)
	list, err := api.List(read, metav1.ListOptions{LabelSelector: selector})
	if err != nil {
		return err
	}
	for i := range list.Items {
		state[list.Items[i].Name] = &list.Items[i]
	}
	if err := apply(); err != nil {
		return err
	}
	cancel()
	call, stop := context.WithTimeout(ctx, 5*time.Second)
	defer stop()
	timeout := int64(3)
	stream, err := api.Watch(call, metav1.ListOptions{LabelSelector: selector, ResourceVersion: list.ResourceVersion, TimeoutSeconds: &timeout})
	if err != nil {
		return err
	}
	defer stream.Stop()
	for {
		select {
		case <-call.Done():
			return nil
		case event, ok := <-stream.ResultChan():
			if !ok {
				return nil
			}
			if event.Type == watch.Error {
				return errors.New("EndpointSlice watch requires a relist")
			}
			item, ok := event.Object.(*discoveryv1.EndpointSlice)
			if !ok {
				return fmt.Errorf("unexpected EndpointSlice watch event %s", event.Type)
			}
			switch event.Type {
			case watch.Added, watch.Modified:
				state[item.Name] = item
			case watch.Deleted:
				delete(state, item.Name)
			default:
				continue
			}
			if err := apply(); err != nil {
				return err
			}
		}
	}
}

func selectTargets(routes map[string]Route, state map[string]*discoveryv1.EndpointSlice) []routing.Target {
	found := make(map[string]routing.Target)
	for _, slice := range state {
		route, ok := routes[slice.Labels[discoveryv1.LabelServiceName]]
		if !ok || (slice.AddressType != discoveryv1.AddressTypeIPv4 && slice.AddressType != discoveryv1.AddressTypeIPv6) {
			continue
		}
		grpcPort := false
		for _, port := range slice.Ports {
			if port.Name != nil && *port.Name == "grpc" && port.Port != nil && *port.Port == WorkerPort &&
				(port.Protocol == nil || *port.Protocol == "TCP") {
				grpcPort = true
			}
		}
		if !grpcPort {
			continue
		}
		for _, ep := range slice.Endpoints {
			c := ep.Conditions
			if c.Ready == nil || !*c.Ready || c.Serving != nil && !*c.Serving ||
				c.Terminating != nil && *c.Terminating || ep.TargetRef == nil ||
				ep.TargetRef.Kind != "Pod" || ep.TargetRef.UID == "" || ep.TargetRef.Name == "" {
				continue
			}
			for _, address := range ep.Addresses {
				ip := net.ParseIP(address)
				if ip == nil || ip.IsUnspecified() || ip.IsLoopback() || ip.IsMulticast() ||
					(ip.To4() != nil) != (slice.AddressType == discoveryv1.AddressTypeIPv4) {
					continue
				}
				name := ep.TargetRef.Name + "/" + string(ep.TargetRef.UID)
				target := routing.Target{Name: name, Address: net.JoinHostPort(ip.String(), strconv.Itoa(WorkerPort)), Key: route.Key()}
				if previous, exists := found[name]; !exists || target.Address < previous.Address {
					found[name] = target
				}
			}
		}
	}
	targets := make([]routing.Target, 0, len(found))
	for _, target := range found {
		targets = append(targets, target)
	}
	slices.SortFunc(targets, func(a, b routing.Target) int {
		if a.Name < b.Name {
			return -1
		}
		if a.Name > b.Name {
			return 1
		}
		return 0
	})
	return targets
}
