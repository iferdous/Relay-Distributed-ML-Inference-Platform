// Package gateway serves the unbatched Relay inference endpoint.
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
	"strings"
	"sync/atomic"
	"time"

	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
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

type Config struct {
	Deadline    time.Duration
	MaxInFlight int
	APIToken    string
}

type Gateway struct {
	cfg     Config
	client  relayv1.InferenceClient
	health  healthpb.HealthClient
	slots   chan struct{}
	metrics *metrics
	logger  *slog.Logger
	events  atomic.Uint64
}

func New(cfg Config, client relayv1.InferenceClient, health healthpb.HealthClient, logger *slog.Logger) (*Gateway, error) {
	if cfg.Deadline <= 0 || cfg.MaxInFlight <= 0 {
		return nil, errors.New("deadline and admission capacity must be positive")
	}
	return &Gateway{cfg: cfg, client: client, health: health, slots: make(chan struct{}, cfg.MaxInFlight),
		metrics: newMetrics(), logger: logger}, nil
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

// MetricsHandler is served on a separate listener so only the prediction
// service and its health checks are reachable through the public port.
func (g *Gateway) MetricsHandler() http.Handler {
	mux := http.NewServeMux()
	mux.Handle("GET /metrics", promhttp.HandlerFor(g.metrics.registry, promhttp.HandlerOpts{}))
	return mux
}

func (g *Gateway) ready(w http.ResponseWriter, r *http.Request) {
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
	finish := func(code int, outcome string) {
		elapsed := time.Since(started)
		g.metrics.finish(code, outcome, elapsed.Seconds())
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
	if r.PathValue("model") != modelName {
		fail(failure{404, "model_not_found", "Model not found."})
		return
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
	g.metrics.demand.Inc()
	if ctx.Err() != nil {
		fail(expired)
		return
	}
	select {
	case g.slots <- struct{}{}:
		g.metrics.admitted.Inc()
		g.metrics.inflight.Inc()
		defer func() {
			g.metrics.inflight.Dec()
			<-g.slots
		}()
	default:
		fail(overloaded)
		return
	}

	rpcStarted := time.Now()
	reply, err := g.client.PredictBatch(ctx, &relayv1.PredictBatchRequest{
		Model: modelName, Version: modelVersion, SchemaRevision: schemaRevision,
		Items: []*relayv1.PredictItem{{RequestId: id, Input: &relayv1.PredictItem_Sentiment{
			Sentiment: &relayv1.SentimentInput{Text: text},
		}}},
	})
	g.metrics.rpcTime.Observe(time.Since(rpcStarted).Seconds())
	if err != nil || ctx.Err() != nil {
		fail(rpcFailure(ctx, err))
		return
	}
	prediction, problem := verifiedPrediction(reply, id)
	if problem != nil {
		fail(*problem)
		return
	}
	g.observeWorker(reply.GetTiming())
	finish(http.StatusOK, "success")
	writeJSON(w, http.StatusOK, map[string]any{
		"request_id": id, "model": modelName, "version": modelVersion,
		"prediction": map[string]any{"label": prediction.GetLabel(), "confidence": prediction.GetConfidence()},
	})
}

func rpcFailure(ctx context.Context, err error) failure {
	if errors.Is(ctx.Err(), context.DeadlineExceeded) {
		return expired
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

func verifiedPrediction(reply *relayv1.PredictBatchResponse, requestID string) (*relayv1.SentimentPrediction, *failure) {
	if reply.GetModel() != modelName || reply.GetVersion() != modelVersion ||
		reply.GetSchemaRevision() != schemaRevision || len(reply.GetResults()) != 1 ||
		reply.GetResults()[0].GetRequestId() != requestID {
		return nil, &internal
	}
	item := reply.GetResults()[0]
	if item.GetFailure().GetCode() == relayv1.ItemFailure_INVALID_INPUT {
		return nil, &invalid
	}
	p := item.GetSentiment()
	if p == nil || (p.GetLabel() != "positive" && p.GetLabel() != "negative") ||
		p.GetConfidence() < 0 || p.GetConfidence() > 1 || math.IsNaN(p.GetConfidence()) {
		return nil, &internal
	}
	return p, nil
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
