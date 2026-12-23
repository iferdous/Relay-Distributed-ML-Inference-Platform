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
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/batcher"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/cluster"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gateway"
	relayv1 "github.com/iferdous/Relay-Distributed-ML-Inference-Platform/gen/relay/v1"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/routing"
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
	namespace := flag.String("kubernetes-namespace", "", "use in-cluster EndpointSlice discovery in this namespace")
	workers := flag.String("workers", "", "comma-separated name=host:port replicas")
	policy := flag.String("routing-policy", routing.LeastOutstanding, "round-robin or least-outstanding")
	drift := flag.Bool("drift", false, "enable bounded sentiment summaries on the metrics listener")
	logAttempts := flag.Bool("routing-log-attempts", false, "log each replica attempt for controlled drills")
	quarantineFailures := flag.Int("routing-quarantine-failures", 2, "consecutive unavailable attempts before quarantine")
	cooldown := flag.Duration("routing-quarantine-cooldown", time.Second, "minimum quarantine before readiness recheck")
	batchSlots := flag.Int("batch-slots", 1, "simultaneous scheduler dispatches")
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

	logger := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	cfg := gateway.Config{Deadline: *deadline, MaxInFlight: *maxInFlight, APIToken: token, LogAttempts: *logAttempts, Drift: *drift}
	var client relayv1.InferenceClient
	var health healthpb.HealthClient
	var connections []*grpc.ClientConn
	defer func() {
		for _, conn := range connections {
			_ = conn.Close()
		}
	}()
	dial := func(target string) (*grpc.ClientConn, error) {
		connection, err := workerConnection(target)
		if err != nil {
			return nil, fmt.Errorf("create worker channel: %w", err)
		}
		connections = append(connections, connection)
		return connection, nil
	}
	var discovery *cluster.Discovery
	routingConfig := routing.Config{
		Policy: *policy, Interval: 150 * time.Millisecond, Timeout: 100 * time.Millisecond,
		StaleAfter: 600 * time.Millisecond, Cooldown: *cooldown, FailureThreshold: *quarantineFailures,
	}
	if *namespace != "" {
		if *workers != "" {
			return errors.New("choose Kubernetes discovery or static worker targets")
		}
		kube, err := cluster.Client()
		if err != nil {
			return err
		}
		cfg.Replicas, err = routing.New(routingConfig, nil, logger)
		if err != nil {
			return err
		}
		defer cfg.Replicas.Close()
		discovery = cluster.NewDiscovery(kube, *namespace, cfg.Replicas, func(target routing.Target) (routing.Endpoint, func() error, error) {
			conn, err := workerConnection(target.Address)
			if err != nil {
				return routing.Endpoint{}, nil, err
			}
			return routing.Endpoint{Name: target.Name, Client: relayv1.NewInferenceClient(conn)}, conn.Close, nil
		}, logger)
		cfg.Catalog = discovery
		discoveryCtx, cancel := context.WithCancel(context.Background())
		done := make(chan struct{})
		go func() { defer close(done); discovery.Run(discoveryCtx) }()
		defer func() { cancel(); <-done }()
	} else if *workers == "" {
		conn, err := dial(*worker)
		if err != nil {
			return err
		}
		client, health = relayv1.NewInferenceClient(conn), healthpb.NewHealthClient(conn)
	} else {
		endpoints, err := replicaEndpoints(*workers, dial)
		if err != nil {
			return err
		}
		cfg.Replicas, err = routing.New(routingConfig, endpoints, logger)
		if err != nil {
			return err
		}
		defer cfg.Replicas.Close()
	}
	if *batchSlots < 1 || *batchSlots > 64 {
		return errors.New("batch-slots must be in [1, 64]")
	}
	if *batchSize != 0 {
		cfg.Batch = &batcher.Config{
			MaxItems: *batchSize, Slots: *batchSlots, QueueItems: 64, PerKeyItems: 32,
			QueueBytes: 512 * 1024, PerKeyBytes: 256 * 1024, Formation: *formation,
			QueueWait: *queueWait, RPCLimit: *deadline, DeadlineReserve: 2 * time.Millisecond,
			LatencyTarget: *target, ItemEstimate: *estimate,
		}
	}
	relay, err := gateway.New(cfg, client, health, logger)
	if err != nil {
		return err
	}
	defer relay.Close()
	if discovery != nil {
		for _, collector := range discovery.Collectors() {
			relay.RegisterCollector(collector)
		}
	}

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
	logger.Info("gateway_listening", "address", apiListener.Addr(), "metrics", metricsListener.Addr(), "worker", *worker, "replicas", *workers, "routing_policy", *policy)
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

func workerConnection(target string) (*grpc.ClientConn, error) {
	return grpc.NewClient(target,
		grpc.WithTransportCredentials(insecure.NewCredentials()),
		grpc.WithDisableRetry(),
		grpc.WithDefaultCallOptions(grpc.MaxCallSendMsgSize(grpcMessageLimit), grpc.MaxCallRecvMsgSize(grpcMessageLimit)),
	)
}

var replicaName = regexp.MustCompile("^[a-z][a-z0-9-]{0,31}$")

func replicaEndpoints(setting string, dial func(string) (*grpc.ClientConn, error)) ([]routing.Endpoint, error) {
	entries := strings.Split(setting, ",")
	if len(entries) > 32 {
		return nil, errors.New("configure at most 32 replicas")
	}
	endpoints := make([]routing.Endpoint, 0, len(entries))
	names, targets := make(map[string]bool), make(map[string]bool)
	for _, entry := range entries {
		name, target, ok := strings.Cut(strings.TrimSpace(entry), "=")
		host, portText, splitErr := net.SplitHostPort(target)
		port, portErr := strconv.Atoi(portText)
		if !ok || !replicaName.MatchString(name) || names[name] || targets[target] ||
			splitErr != nil || strings.TrimSpace(host) != host || host == "" ||
			portErr != nil || port < 1 || port > 65535 {
			return nil, fmt.Errorf("invalid or duplicate replica %q", entry)
		}
		conn, err := dial(target)
		if err != nil {
			return nil, err
		}
		names[name], targets[target] = true, true
		endpoints = append(endpoints, routing.Endpoint{Name: name, Client: relayv1.NewInferenceClient(conn)})
	}
	return endpoints, nil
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
