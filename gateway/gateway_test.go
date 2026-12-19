package gateway

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/status"
)

type fakePrediction func(context.Context, *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error)

func (f fakePrediction) PredictBatch(ctx context.Context, req *relayv1.PredictBatchRequest, _ ...grpc.CallOption) (*relayv1.PredictBatchResponse, error) {
	return f(ctx, req)
}

type fakeHealth struct{}

func (fakeHealth) Check(context.Context, *healthpb.HealthCheckRequest, ...grpc.CallOption) (*healthpb.HealthCheckResponse, error) {
	return &healthpb.HealthCheckResponse{Status: healthpb.HealthCheckResponse_SERVING}, nil
}
func (fakeHealth) List(context.Context, *healthpb.HealthListRequest, ...grpc.CallOption) (*healthpb.HealthListResponse, error) {
	return nil, status.Error(codes.Unimplemented, "test")
}
func (fakeHealth) Watch(context.Context, *healthpb.HealthCheckRequest, ...grpc.CallOption) (grpc.ServerStreamingClient[healthpb.HealthCheckResponse], error) {
	return nil, status.Error(codes.Unimplemented, "test")
}

func makeGateway(t *testing.T, worker fakePrediction, cap int, token string) *Gateway {
	t.Helper()
	g, err := New(Config{Deadline: 400 * time.Millisecond, MaxInFlight: cap, APIToken: token},
		worker, fakeHealth{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	return g
}

func response(req *relayv1.PredictBatchRequest) *relayv1.PredictBatchResponse {
	return &relayv1.PredictBatchResponse{
		Model: req.GetModel(), Version: req.GetVersion(), SchemaRevision: req.GetSchemaRevision(),
		Results: []*relayv1.PredictItemResult{{
			RequestId: req.GetItems()[0].GetRequestId(),
			Outcome: &relayv1.PredictItemResult_Sentiment{
				Sentiment: &relayv1.SentimentPrediction{Label: "positive", Confidence: .9},
			},
		}},
		Timing: &relayv1.Timings{InferenceMs: 4},
	}
}

func post(handler http.Handler, body string, headers map[string]string) *httptest.ResponseRecorder {
	r := httptest.NewRequest("POST", "/v1/models/sentiment/predict", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	for name, value := range headers {
		r.Header.Set(name, value)
	}
	w := httptest.NewRecorder()
	handler.ServeHTTP(w, r)
	return w
}

func TestGatewayValidatesInputAndPinsVersion(t *testing.T) {
	worker := fakePrediction(func(_ context.Context, req *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		if req.GetModel() != "sentiment" || req.GetVersion() != "v1" || req.GetSchemaRevision() != 1 ||
			len(req.GetItems()) != 1 || req.GetItems()[0].GetRequestId() == "" ||
			req.GetItems()[0].GetSentiment().GetText() != "Positive 𐍈" {
			t.Errorf("unexpected RPC request: %s", req)
		}
		return response(req), nil
	})
	handler := makeGateway(t, worker, 1, "test-token").Handler()
	for _, tc := range []struct {
		body string
		want int
	}{
		{`{"text":"Positive \ud800\udf48"}`, 200}, {`{"text":"\ud800"}`, 400},
		{`{"text":"one","text":"two"}`, 400}, {`{"text":"one","extra":true}`, 400},
		{`{"text":" "}`, 400}, {`{"TEXT":"one"}`, 400}, {`{"text":"one"}[]`, 400},
		{`{"text":"` + strings.Repeat("𐍈", 4096) + `"}`, 413},
	} {
		got := post(handler, tc.body, map[string]string{"Authorization": "Bearer test-token"})
		if got.Code != tc.want {
			t.Fatalf("got %d, want %d: %s", got.Code, tc.want, got.Body)
		}
	}
	if got := post(handler, `{"text":"positive"}`, nil); got.Code != 401 {
		t.Fatalf("missing bearer token returned %d", got.Code)
	}
	if got := post(handler, `{"text":"positive"}`, map[string]string{
		"Authorization": "Bearer test-token", "X-Relay-Timeout-Ms": "0",
	}); got.Code != 400 {
		t.Fatalf("invalid budget returned %d", got.Code)
	}
}

func TestGatewayMapsTransportAndValidatesWorkerIdentity(t *testing.T) {
	for _, tc := range []struct {
		name string
		rpc  codes.Code
		want int
	}{
		{"mismatched_worker", codes.OK, 500}, {"wrong_worker_contract", codes.InvalidArgument, 500},
		{"worker_unavailable", codes.Unavailable, 503}, {"worker_overloaded", codes.ResourceExhausted, 429},
		{"worker_deadline", codes.DeadlineExceeded, 504},
	} {
		t.Run(tc.name, func(t *testing.T) {
			worker := fakePrediction(func(_ context.Context, req *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
				if tc.rpc != codes.OK {
					return nil, status.Error(tc.rpc, "private diagnostic")
				}
				reply := response(req)
				reply.Results[0].RequestId = "different"
				return reply, nil
			})
			got := post(makeGateway(t, worker, 1, "").Handler(), `{"text":"input"}`, nil)
			if got.Code != tc.want || strings.Contains(got.Body.String(), "private diagnostic") {
				t.Fatalf("got %d: %s, want %d", got.Code, got.Body, tc.want)
			}
		})
	}
}

func TestGatewayBoundsAdmissionAndPropagatesDeadline(t *testing.T) {
	started := make(chan struct{})
	worker := fakePrediction(func(ctx context.Context, req *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		close(started)
		<-ctx.Done()
		return nil, ctx.Err()
	})
	g := makeGateway(t, worker, 1, "")
	handler := g.Handler()
	finished := make(chan *httptest.ResponseRecorder, 1)
	go func() {
		finished <- post(handler, `{"text":"slow"}`, map[string]string{"X-Relay-Timeout-Ms": "120"})
	}()
	select {
	case <-started:
	case <-time.After(time.Second):
		t.Fatal("worker was not called")
	}
	if got := post(handler, `{"text":"crowded"}`, nil); got.Code != 429 {
		t.Fatalf("capacity returned %d", got.Code)
	}
	select {
	case got := <-finished:
		var payload map[string]string
		err := json.Unmarshal(got.Body.Bytes(), &payload)
		if got.Code != 504 || err != nil || payload["code"] != "deadline_exceeded" {
			t.Fatalf("deadline returned %d %s", got.Code, got.Body)
		}
	case <-time.After(time.Second):
		t.Fatal("worker did not receive the deadline")
	}
	w := httptest.NewRecorder()
	g.MetricsHandler().ServeHTTP(w, httptest.NewRequest("GET", "/metrics", nil))
	if body := w.Body.String(); !strings.Contains(body, `relay_gateway_inflight 0`) ||
		!strings.Contains(body, `relay_valid_prediction_requests_total{model="sentiment",version="v1"} 2`) {
		t.Fatalf("wrong admission metrics: %s", body)
	}
}
