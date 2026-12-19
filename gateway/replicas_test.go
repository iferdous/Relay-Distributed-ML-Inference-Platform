package gateway

import (
	"context"
	"io"
	"log/slog"
	"net/http"
	"sync/atomic"
	"testing"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

type testReplica struct {
	fakePrediction
	name string
}

func (r testReplica) Describe(context.Context, *relayv1.DescribeRequest, ...grpc.CallOption) (*relayv1.DescribeResponse, error) {
	return &relayv1.DescribeResponse{InstanceId: r.name, Readiness: relayv1.DescribeResponse_READY,
		Model: "sentiment", Version: "v1", SchemaRevision: 1, InputWidth: 128, Slots: 2, MaxBatchSize: 4}, nil
}

func replicaGateway(t *testing.T, primary, alternate fakePrediction) *Gateway {
	t.Helper()
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	pool, err := routing.New(routing.Config{Policy: routing.RoundRobin, Interval: time.Millisecond * 10,
		Timeout: time.Millisecond * 5, StaleAfter: time.Second, Cooldown: time.Second, FailureThreshold: 2},
		[]routing.Endpoint{{Name: "a", Client: testReplica{primary, "a"}}, {Name: "b", Client: testReplica{alternate, "b"}}}, logger)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)
	wait := time.NewTicker(time.Millisecond)
	defer wait.Stop()
	limit := time.After(time.Second)
	for {
		snap := pool.Snapshot()
		if snap[0].Status == "ready" && snap[1].Status == "ready" {
			break
		}
		select {
		case <-limit:
			t.Fatal("replicas never became ready")
		case <-wait.C:
		}
	}
	g, err := New(Config{Deadline: 400 * time.Millisecond, MaxInFlight: 8, Replicas: pool}, nil, nil, logger)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(g.Close)
	return g
}

func TestReplicaRetryRetainsIDAndOriginalDeadline(t *testing.T) {
	var originalID string
	var originalDeadline time.Time
	first := func(ctx context.Context, r *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		originalID = r.Items[0].RequestId
		originalDeadline, _ = ctx.Deadline()
		return nil, status.Error(codes.Unavailable, "lost")
	}
	next := func(ctx context.Context, r *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		deadline, _ := ctx.Deadline()
		if r.Items[0].RequestId != originalID || r.Version != "v1" || !deadline.Equal(originalDeadline) {
			t.Fatalf("altered retry identity, version or deadline: %v, %v", r, deadline)
		}
		return response(r), nil
	}
	g := replicaGateway(t, first, next)
	w := post(g.Handler(), `{"text":"Good."}`, nil)
	if w.Code != http.StatusOK {
		t.Fatalf("retry should return one success: %d %s", w.Code, w.Body)
	}
}

func TestReplicaSuppressesIneligibleRetries(t *testing.T) {
	for _, test := range []struct {
		name     string
		code     codes.Code
		timeout  string
		credits  int
		expected int
	}{
		{"overload", codes.ResourceExhausted, "400", 20, 429},
		{"invalid", codes.InvalidArgument, "400", 20, 500},
		{"worker deadline", codes.DeadlineExceeded, "400", 20, 504},
		{"insufficient deadline", codes.Unavailable, "35", 20, 503},
		{"empty budget", codes.Unavailable, "400", 0, 503},
	} {
		t.Run(test.name, func(t *testing.T) {
			first := func(context.Context, *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
				return nil, status.Error(test.code, "test")
			}
			var retried atomic.Int32
			next := func(_ context.Context, r *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
				retried.Add(1)
				return response(r), nil
			}
			g := replicaGateway(t, first, next)
			g.retry.credits = test.credits
			w := post(g.Handler(), `{"text":"Good."}`, map[string]string{"X-Relay-Timeout-Ms": test.timeout})
			if w.Code != test.expected || retried.Load() != 0 {
				t.Fatalf("status=%d attempts on alternate=%d", w.Code, retried.Load())
			}
		})
	}
}

func TestReplicaRetryExcludesDeadBatchItems(t *testing.T) {
	waiting, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	canceled, stop := context.WithCancel(waiting)
	first := func(context.Context, *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		stop()
		return nil, status.Error(codes.Unavailable, "transport")
	}
	next := func(_ context.Context, r *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		if len(r.Items) != 1 || r.Items[0].RequestId != "live" {
			t.Fatalf("wrong retry batch: %v", r)
		}
		return response(r), nil
	}
	g := replicaGateway(t, first, next)
	results, err := g.dispatch(waiting, sentimentKey, []batcher.Item{
		{ID: "canceled", Text: "One", Context: canceled},
		{ID: "live", Text: "Two", Context: waiting},
	})
	if err != nil || len(results) != 2 || results[0].ID != "live" || results[0].Err != nil ||
		results[1].ID != "canceled" || results[1].Err != context.Canceled {
		t.Fatalf("unexpected batch outcomes: %+v %v", results, err)
	}
}

func TestRetryBudgetHasTwoBurstCreditsAndTenPercentRefill(t *testing.T) {
	b := retryBudget{credits: 20}
	if !b.spend() || !b.spend() || b.spend() {
		t.Fatal("invalid burst budget")
	}
	for range 9 {
		b.earn()
	}
	if b.spend() {
		t.Fatal("retry granted too early")
	}
	b.earn()
	if !b.spend() || b.spend() {
		t.Fatal("invalid refill")
	}
}
