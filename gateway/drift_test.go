package gateway

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"github.com/prometheus/client_golang/prometheus"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestDriftCountsOnlyFinalValidatedSentimentObservations(t *testing.T) {
	worker := fakePrediction(func(_ context.Context, req *relayv1.PredictBatchRequest) (*relayv1.PredictBatchResponse, error) {
		if req.GetItems()[0].GetSentiment().GetText() == "failure" {
			return nil, status.Error(codes.Unavailable, "lab failure")
		}
		result := response(req)
		result.Results[0].GetSentiment().Truncated = true
		return result, nil
	})
	g, err := New(Config{Deadline: time.Second, MaxInFlight: 1, Drift: true},
		worker, fakeHealth{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatal(err)
	}
	defer g.Close()
	if got := post(g.Handler(), `{"text":" "}`, nil); got.Code != 400 {
		t.Fatal(got.Code)
	}
	if got := post(g.Handler(), `{"text":"failure"}`, nil); got.Code != 503 {
		t.Fatal(got.Code)
	}
	payload, _ := json.Marshal(map[string]string{"text": strings.Repeat("é", 63)})
	if got := post(g.Handler(), string(payload), nil); got.Code != 200 {
		t.Fatal(got.Code)
	}
	want := driftCounts{Offered: 2, Length: [4]int{1}, Label: [2]int{0, 1}, Truncation: [2]int{0, 1}}
	done := time.Now().Add(time.Second)
	for time.Now().Before(done) {
		g.drift.mu.RLock()
		var combined driftCounts
		for _, v := range g.drift.counts {
			c := v["v1"]
			combined.Offered += c.Offered
			combined.Length[0] += c.Length[0]
			combined.Truncation[1] += c.Truncation[1]
			combined.Label[1] += c.Label[1]
		}
		g.drift.mu.RUnlock()
		if combined == want {
			w := httptest.NewRecorder()
			g.Handler().ServeHTTP(w, httptest.NewRequest("GET", "/drift/v1/windows?start=0", nil))
			if w.Code != 404 {
				t.Fatal(w.Code)
			}
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("did not observe exactly one successful aggregate")
}

func TestFullDriftBufferRecordsLossWithoutBlocking(t *testing.T) {
	d := &driftCollector{events: make(chan driftEvent)}
	d.dropped = prometheus.NewCounter(prometheus.CounterOpts{Name: "test_drift_drops"})
	d.enqueue(driftEvent{window: 20})
	if d.lastLoss.Load() != 20 {
		t.Fatal("a full buffer hid the missing window")
	}
}
