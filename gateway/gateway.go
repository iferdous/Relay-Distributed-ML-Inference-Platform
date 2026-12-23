// Package gateway serves the Relay inference endpoint.
package gateway

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"log/slog"
	"math"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"google.golang.org/grpc/codes"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/status"
)

const (
	modelName      = "sentiment"
	modelVersion   = "v1"
	schemaRevision = 1
	clientCanceled = 499
)

// Catalog resolves a stable serving contract once at HTTP ingress.
type Catalog interface {
	Assign(model, id string) (batcher.Key, int64, bool)
	Keys() []batcher.Key
}

type Config struct {
	Deadline    time.Duration
	MaxInFlight int
	APIToken    string
	Batch       *batcher.Config
	Replicas    *routing.Pool
	LogAttempts bool
	Drift       bool
	Catalog     Catalog
}

type Gateway struct {
	cfg       Config
	client    predictionClient
	health    healthpb.HealthClient
	slots     chan struct{}
	metrics   *metrics
	logger    *slog.Logger
	events    atomic.Uint64
	scheduler *batcher.Scheduler
	routing   *replicaMetrics
	retry     retryBudget
	drift     *driftCollector
}

func New(cfg Config, client predictionClient, health healthpb.HealthClient, logger *slog.Logger) (*Gateway, error) {
	if cfg.Deadline <= 0 || cfg.MaxInFlight <= 0 {
		return nil, errors.New("deadline and admission capacity must be positive")
	}
	g := &Gateway{cfg: cfg, client: client, health: health, slots: make(chan struct{}, cfg.MaxInFlight),
		metrics: newMetrics(), logger: logger}
	if cfg.Replicas != nil {
		g.routing = newReplicaMetrics(g.metrics.registry, cfg.Replicas)
		g.retry.credits = 20
	}
	if cfg.Batch != nil {
		settings := *cfg.Batch
		if cfg.Catalog != nil {
			settings.Keys, settings.DynamicKeys = nil, true
		} else {
			settings.Keys = []batcher.Key{sentimentKey}
		}
		observed := newBatchMetrics(g.metrics.registry)
		scheduler, err := batcher.New(settings, g.dispatch, observed.observe)
		if err != nil {
			return nil, err
		}
		g.scheduler = scheduler
		registerBatchGauges(g.metrics.registry, scheduler, settings.MaxItems)
		registerModelLoad(g)
	}
	if cfg.Drift {
		g.drift = newDriftCollector()
		g.RegisterCollector(g.drift.dropped)
	}
	return g, nil
}

// Close releases the optional batch scheduler and any pending requests.
func (g *Gateway) Close() {
	if g.drift != nil {
		g.drift.close()
	}
	if g.scheduler != nil {
		g.scheduler.Close()
	}
}

func (g *Gateway) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "live"})
	})
	mux.HandleFunc("GET /readyz", g.ready)
	mux.HandleFunc("POST /v1/models/{model}/predict", g.predict)
	return mux
}

// RegisterCollector exposes cluster discovery telemetry on the private metrics listener.
func (g *Gateway) RegisterCollector(collector prometheus.Collector) {
	g.metrics.registry.MustRegister(collector)
}

// MetricsHandler is served on a separate listener so only the prediction
// service and its health checks are reachable through the public port.
func (g *Gateway) MetricsHandler() http.Handler {
	mux := http.NewServeMux()
	if g.drift != nil {
		mux.HandleFunc("GET /drift/v1/windows", g.drift.snapshot)
	}
	gather := promhttp.HandlerFor(g.metrics.registry, promhttp.HandlerOpts{})
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, r *http.Request) {
		// Materialize known counters before gathering, even before the first
		// valid public request. A quiet route and absent telemetry differ.
		if g.cfg.Catalog != nil {
			for _, key := range g.cfg.Catalog.Keys() {
				g.metrics.demand.WithLabelValues(key.Model, key.Version)
			}
		}
		gather.ServeHTTP(w, r)
	})
	return mux
}

func (g *Gateway) ready(w http.ResponseWriter, r *http.Request) {
	if g.cfg.Replicas != nil {
		keys := []batcher.Key{sentimentKey}
		if g.cfg.Catalog != nil {
			keys = g.cfg.Catalog.Keys()
		}
		for _, key := range keys {
			if g.cfg.Replicas.Ready(key) {
				writeJSON(w, http.StatusOK, map[string]string{"status": "ready"})
				return
			}
		}
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 200*time.Millisecond)
	defer cancel()
	reply, err := g.health.Check(ctx, &healthpb.HealthCheckRequest{Service: relayv1.Inference_ServiceDesc.ServiceName})
	if err != nil || reply.GetStatus() != healthpb.HealthCheckResponse_SERVING {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"status": "unavailable"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"status": "ready"})
}

type failure struct {
	status  int
	code    string
	message string
}

var (
	invalid     = failure{400, "invalid_request", "Invalid prediction request."}
	tooLarge    = failure{413, "request_too_large", "Request body exceeds the byte limit."}
	overloaded  = failure{429, "overloaded", "Inference capacity is full."}
	unavailable = failure{503, "unavailable", "Inference worker unavailable."}
	expired     = failure{504, "deadline_exceeded", "The inference deadline expired."}
	internal    = failure{500, "internal_error", "Inference failed."}
)

func (g *Gateway) predict(w http.ResponseWriter, r *http.Request) {
	started := time.Now()
	id := rand.Text()
	var key batcher.Key
	finish := func(code int, outcome string) {
		elapsed := time.Since(started)
		g.metrics.finish(code, outcome, elapsed.Seconds())
		if key.Model != "" {
			g.metrics.modelRequests.WithLabelValues(key.Model, key.Version, strconv.Itoa(code)).Inc()
			g.metrics.modelTime.WithLabelValues(key.Model, key.Version).Observe(elapsed.Seconds())
		}
		if code >= 500 || g.events.Add(1)%100 == 1 {
			g.logger.Info("prediction", "request_id", id, "outcome", outcome, "status", code,
				"duration_ms", float64(elapsed)/float64(time.Millisecond))
		}
	}
	fail := func(f failure) {
		if r.Context().Err() != nil {
			finish(clientCanceled, "client_canceled")
			return
		}
		finish(f.status, f.code)
		writeJSON(w, f.status, map[string]string{"request_id": id, "code": f.code, "message": f.message})
	}

	if g.cfg.APIToken != "" {
		token, present := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if !present || subtle.ConstantTimeCompare([]byte(token), []byte(g.cfg.APIToken)) != 1 {
			w.Header().Set("WWW-Authenticate", "Bearer")
			fail(failure{401, "unauthorized", "A valid bearer token is required."})
			return
		}
	}
	model := r.PathValue("model")
	if model != modelName && (g.cfg.Catalog == nil || model != "embedding") {
		fail(failure{404, "model_not_found", "Model not found."})
		return
	}
	key = sentimentKey
	if g.cfg.Catalog != nil {
		var ok bool
		var revision int64
		key, revision, ok = g.cfg.Catalog.Assign(model, id)
		if !ok {
			key = batcher.Key{}
			fail(unavailable)
			return
		}
		w.Header().Set("X-Relay-Route-Revision", strconv.FormatInt(revision, 10))
		w.Header().Set("X-Relay-Assigned-Version", key.Version)
	}
	budget, err := requestBudget(r.Header.Values("X-Relay-Timeout-Ms"), g.cfg.Deadline)
	if err != nil {
		fail(invalid)
		return
	}
	ctx, cancel := context.WithDeadline(r.Context(), started.Add(budget))
	defer cancel()
	deadline, _ := ctx.Deadline()
	// The general HTTP server read timeout also covers rejected and idle clients.
	_ = http.NewResponseController(w).SetReadDeadline(deadline)
	text, err := predictionText(w, r)
	_ = http.NewResponseController(w).SetReadDeadline(time.Time{})
	if err != nil {
		var tooBig *http.MaxBytesError
		var timeout net.Error
		switch {
		case errors.Is(ctx.Err(), context.DeadlineExceeded), errors.As(err, &timeout) && timeout.Timeout():
			fail(expired)
		case errors.As(err, &tooBig):
			fail(tooLarge)
		default:
			fail(invalid)
		}
		return
	}
	g.metrics.demand.WithLabelValues(key.Model, key.Version).Inc()
	var event driftEvent
	observe := g.drift != nil && key.Model == "sentiment" && key.Schema == schemaRevision && key.Width == sentimentKey.Width
	if observe {
		event = sentimentDriftEvent(key, time.Now())
		g.drift.enqueue(event)
	}
	if ctx.Err() != nil {
		fail(expired)
		return
	}
	result := g.infer(ctx, key, batcher.Item{ID: id, Text: text})
	if result.Err != nil || ctx.Err() != nil {
		fail(rpcFailure(ctx, result.Err))
		return
	}
	if observe {
		g.drift.enqueue(event.success(text, result))
	}
	finish(http.StatusOK, "success")
	prediction := map[string]any{"label": result.Label, "confidence": result.Confidence}
	if key.Model == "embedding" {
		prediction = map[string]any{"embedding": result.Embedding, "dimensions": len(result.Embedding)}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"request_id": id, "model": key.Model, "version": key.Version, "prediction": prediction,
	})
}

func rpcFailure(ctx context.Context, err error) failure {
	switch {
	case errors.Is(ctx.Err(), context.DeadlineExceeded), errors.Is(err, context.DeadlineExceeded):
		return expired
	case errors.Is(err, batcher.ErrQueueFull), errors.Is(err, batcher.ErrQueueWait):
		return overloaded
	case errors.Is(err, batcher.ErrClosed), errors.Is(err, context.Canceled):
		return unavailable
	case errors.Is(err, errItemInput):
		return invalid
	}
	switch status.Code(err) {
	case codes.ResourceExhausted:
		return overloaded
	case codes.Unavailable, codes.Canceled:
		return unavailable
	case codes.DeadlineExceeded:
		return expired
	default:
		return internal
	}
}

func (g *Gateway) observeWorker(t *relayv1.Timings) {
	if t == nil {
		return
	}
	for phase, millis := range map[string]float64{
		"preprocess": t.GetPreprocessMs(), "inference": t.GetInferenceMs(), "postprocess": t.GetPostprocessMs(),
	} {
		if millis >= 0 && !math.IsInf(millis, 0) {
			g.metrics.worker.WithLabelValues(phase).Observe(millis / 1000)
		}
	}
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
