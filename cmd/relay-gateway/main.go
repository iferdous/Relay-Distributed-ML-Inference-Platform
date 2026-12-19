package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gateway"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	healthpb "google.golang.org/grpc/health/grpc_health_v1"
)

const grpcMessageLimit = 576 * 1024

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run() error {
	listen := flag.String("listen", "127.0.0.1:8080", "HTTP API listen address")
	metrics := flag.String("metrics-listen", "127.0.0.1:9090", "Prometheus listen address")
	worker := flag.String("worker", "127.0.0.1:50051", "private gRPC worker target")
	tokenPath := flag.String("api-token-file", "", "optional bearer token file for prediction requests")
	deadline := flag.Duration("deadline", 400*time.Millisecond, "maximum prediction budget")
	maxInFlight := flag.Int("max-in-flight", 8, "maximum admitted predictions without queueing")
	batchSize := flag.Int("batch-size", 0, "maximum batch items, or zero for direct inference")
	formation := flag.Duration("batch-formation", 8*time.Millisecond, "time to form a partial batch")
	queueWait := flag.Duration("batch-queue-wait", 180*time.Millisecond, "maximum scheduler wait including capacity")
	target := flag.Duration("batch-latency-target", 250*time.Millisecond, "soft per-item batching latency target")
	estimate := flag.Duration("batch-item-estimate", 60*time.Millisecond, "estimated worker time per item")
	checkURL := flag.String("check-url", "", "check an HTTP readiness URL and exit")
	flag.Parse()
	if *checkURL != "" {
		return checkReady(*checkURL)
	}
	if *deadline <= 0 || *deadline > 10*time.Second || *maxInFlight < 1 || *maxInFlight > 1024 {
		return errors.New("deadline must be in (0, 10s] and max-in-flight in [1, 1024]")
	}
	var token string
	if *tokenPath != "" {
		data, err := os.ReadFile(*tokenPath)
		if err != nil {
			return fmt.Errorf("read API token file: %w", err)
		}
		token = strings.TrimSpace(string(data))
		if token == "" || len(token) > 4096 {
			return errors.New("invalid API token file")
		}
	}

	connection, err := grpc.NewClient(*worker,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDisableRetry(),
		grpc.WithDefaultCallOptions(grpc.MaxCallSendMsgSize(grpcMessageLimit), grpc.MaxCallRecvMsgSize(grpcMessageLimit)),
	)
	if err != nil {
		return fmt.Errorf("create worker channel: %w", err)
	}
	defer connection.Close()

	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	cfg := gateway.Config{Deadline: *deadline, MaxInFlight: *maxInFlight, APIToken: token}
	if *batchSize != 0 {
		cfg.Batch = &batcher.Config{
			MaxItems: *batchSize, Slots: 1, QueueItems: 64, PerKeyItems: 32,
			QueueBytes: 512 * 1024, PerKeyBytes: 256 * 1024, Formation: *formation,
			QueueWait: *queueWait, RPCLimit: *deadline, DeadlineReserve: 2 * time.Millisecond,
			LatencyTarget: *target, ItemEstimate: *estimate,
		}
	}
	relay, err := gateway.New(cfg, relayv1.NewInferenceClient(connection), healthpb.NewHealthClient(connection), logger)
	if err != nil {
		return err
	}
	defer relay.Close()

	apiListener, err := net.Listen("tcp", *listen)
	if err != nil {
		return err
	}
	defer apiListener.Close()
	metricsListener, err := net.Listen("tcp", *metrics)
	if err != nil {
		return err
	}
	defer metricsListener.Close()
	api := &http.Server{Handler: relay.Handler(), ReadHeaderTimeout: 2 * time.Second,
		ReadTimeout: 3 * time.Second, WriteTimeout: *deadline + 2*time.Second, IdleTimeout: 30 * time.Second,
		MaxHeaderBytes: 16 * 1024}
	telemetry := &http.Server{Handler: relay.MetricsHandler(), ReadHeaderTimeout: 2 * time.Second,
		ReadTimeout: 3 * time.Second, WriteTimeout: 3 * time.Second, IdleTimeout: 30 * time.Second}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	terminated := make(chan error, 2)
	go func() { terminated <- api.Serve(apiListener) }()
	go func() { terminated <- telemetry.Serve(metricsListener) }()
	logger.Info("gateway_listening", "address", apiListener.Addr(), "metrics", metricsListener.Addr(), "worker", *worker)
	select {
	case <-ctx.Done():
	case err = <-terminated:
		if errors.Is(err, http.ErrServerClosed) {
			err = nil
		}
	}
	shutdown, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return errors.Join(err, api.Shutdown(shutdown), telemetry.Shutdown(shutdown))
}

func checkReady(url string) error {
	client := http.Client{Timeout: time.Second}
	reply, err := client.Get(url)
	if err != nil {
		return err
	}
	defer reply.Body.Close()
	if reply.StatusCode != http.StatusOK {
		return fmt.Errorf("readiness returned %d", reply.StatusCode)
	}
	return nil
}
