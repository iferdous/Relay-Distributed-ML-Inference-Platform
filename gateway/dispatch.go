package gateway

import (
	"context"
	"errors"
	"math"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

var (
	sentimentKey = batcher.Key{Model: modelName, Version: modelVersion, Schema: schemaRevision, Width: 128}
	errItemInput = errors.New("worker rejected an inference item")
)

func (g *Gateway) recordAdmission() {
	g.metrics.admitted.Inc()
	g.metrics.inflight.Inc()
}

func (g *Gateway) infer(ctx context.Context, item batcher.Item) batcher.Result {
	if g.cfg.Replicas != nil && !g.cfg.Replicas.Ready(sentimentKey) {
		g.routing.refusals.WithLabelValues("no_ready_replica").Inc()
		return batcher.Result{Err: status.Error(codes.Unavailable, "no ready compatible replica")}
	}
	item.Context = ctx
	if g.scheduler != nil {
		admitted := false
		result := g.scheduler.Submit(ctx, sentimentKey, item, func() {
			admitted = true
			g.recordAdmission()
		})
		if admitted {
			g.metrics.inflight.Dec()
		}
		return result
	}

	select {
	case g.slots <- struct{}{}:
		g.recordAdmission()
		defer func() {
			g.metrics.inflight.Dec()
			<-g.slots
		}()
	default:
		return batcher.Result{Err: batcher.ErrQueueFull}
	}
	results, err := g.dispatch(ctx, sentimentKey, []batcher.Item{item})
	if err != nil {
		return batcher.Result{Err: err}
	}
	if results[0].ID != item.ID {
		return batcher.Result{Err: batcher.ErrProtocol}
	}
	return results[0]
}

type predictionClient interface {
	PredictBatch(context.Context, *relayv1.PredictBatchRequest, ...grpc.CallOption) (*relayv1.PredictBatchResponse, error)
}

func (g *Gateway) issue(ctx context.Context, key batcher.Key, items []batcher.Item, client predictionClient) ([]batcher.Result, error) {
	message := &relayv1.PredictBatchRequest{
		Model: key.Model, Version: key.Version, SchemaRevision: key.Schema,
		Items: make([]*relayv1.PredictItem, 0, len(items)),
	}
	for _, item := range items {
		message.Items = append(message.Items, &relayv1.PredictItem{
			RequestId: item.ID, Input: &relayv1.PredictItem_Sentiment{Sentiment: &relayv1.SentimentInput{Text: item.Text}},
		})
	}
	start := time.Now()
	reply, err := client.PredictBatch(ctx, message)
	g.metrics.rpcTime.Observe(time.Since(start).Seconds())
	if err != nil {
		return nil, err
	}
	if reply.GetModel() != key.Model || reply.GetVersion() != key.Version || reply.GetSchemaRevision() != key.Schema ||
		len(reply.GetResults()) != len(items) {
		return nil, batcher.ErrProtocol
	}
	results := make([]batcher.Result, 0, len(items))
	for _, response := range reply.GetResults() {
		if response.GetFailure().GetCode() == relayv1.ItemFailure_INVALID_INPUT {
			results = append(results, batcher.Result{ID: response.GetRequestId(), Err: errItemInput})
			continue
		}
		prediction := response.GetSentiment()
		if prediction == nil || (prediction.Label != "positive" && prediction.Label != "negative") ||
			prediction.Confidence < 0 || prediction.Confidence > 1 || math.IsNaN(prediction.Confidence) {
			return nil, batcher.ErrProtocol
		}
		results = append(results, batcher.Result{
			ID: response.GetRequestId(), Label: prediction.Label, Confidence: prediction.Confidence,
		})
	}
	g.observeWorker(reply.GetTiming())
	return results, nil
}
