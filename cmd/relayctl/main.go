package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/cluster"
	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/registry"
)

func main() {
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	if err := run(ctx, os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func s3() (*registry.S3Store, error) {
	return registry.NewS3(os.Getenv("RELAY_S3_URL"), os.Getenv("RELAY_S3_BUCKET"),
		os.Getenv("RELAY_S3_ACCESS_KEY"), os.Getenv("RELAY_S3_SECRET_KEY"))
}

func run(ctx context.Context, args []string) error {
	if len(args) == 0 {
		return errors.New("usage: relayctl migrate|controller|register|deploy|status|wait|activate|retire|routes|rollout|rollout-history|fetch")
	}
	command := args[0]
	flags := flag.NewFlagSet(command, flag.ContinueOnError)
	model := flags.String("model", "", "registered model name")
	version := flags.String("version", "v1", "serving release")
	actor := flags.String("actor", "operator", "authenticated operator's audit label")
	replicas := flags.Int("replicas", 2, "desired worker count")
	source := flags.String("bundle", "-", "read the bundle from this path or stdin")
	digest := flags.String("digest", "", "expected bundle SHA-256")
	output := flags.String("output", "", "verified bundle destination")
	timeout := flags.Duration("timeout", 2*time.Minute, "maximum operation time")
	action := flags.String("action", "", "prepare, observe, decide, rollback or finish")
	operation := flags.String("operation", "", "unique replayable operation ID")
	expected := flags.Int64("expected", 0, "expected route revision")
	weight := flags.Int("weight-bps", 0, "candidate basis points")
	golden := flags.Bool("golden-verified", false, "private candidate golden test passed")
	if err := flags.Parse(args[1:]); err != nil {
		return err
	}
	if flags.NArg() != 0 || *timeout <= 0 {
		return errors.New("invalid arguments or timeout")
	}
	if command == "hold" {
		<-ctx.Done()
		return nil
	}
	if command != "controller" {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, *timeout)
		defer cancel()
	}
	if command == "fetch" {
		store, err := s3()
		if err != nil {
			return err
		}
		if *output == "" {
			return errors.New("fetch requires --output")
		}
		return registry.Materialize(ctx, store, *digest, *output)
	}
	connect, cancel := context.WithTimeout(ctx, 5*time.Second)
	r, err := registry.Open(connect, os.Getenv("RELAY_DATABASE_URL"))
	cancel()
	if err != nil {
		return fmt.Errorf("registry database unavailable: %w", err)
	}
	defer r.DB.Close()
	emit := json.NewEncoder(os.Stdout).Encode
	switch command {
	case "migrate":
		return r.Migrate(ctx)
	case "controller":
		api, err := cluster.Client()
		if err != nil {
			return err
		}
		namespace, worker, tools := os.Getenv("RELAY_NAMESPACE"), os.Getenv("RELAY_WORKER_IMAGE"), os.Getenv("RELAY_TOOLS_IMAGE")
		if namespace == "" || worker == "" || tools == "" {
			return errors.New("controller requires namespace and pinned images")
		}
		migration, stop := context.WithTimeout(ctx, 10*time.Second)
		err = r.Migrate(migration)
		stop()
		if err != nil {
			return err
		}
		c := registry.Controller{Registry: r, Kube: api, Namespace: namespace, WorkerImage: worker, ToolsImage: tools,
			Log: slog.New(slog.NewJSONHandler(os.Stderr, nil))}
		c.Run(ctx)
		return nil
	case "register":
		store, err := s3()
		if err != nil {
			return err
		}
		var input io.Reader = os.Stdin
		if *source != "-" {
			file, err := os.Open(*source)
			if err != nil {
				return err
			}
			defer file.Close()
			input = file
		}
		if err := store.EnsureBucket(ctx); err != nil {
			return err
		}
		result, err := r.Register(ctx, store, *model, *version, input)
		if err != nil {
			return err
		}
		return emit(result)
	case "deploy", "retire":
		if command == "retire" {
			*replicas = 0
		}
		result, err := r.Deploy(ctx, *model, *version, *actor, *replicas, command == "retire")
		if err != nil {
			return err
		}
		return emit(result)
	case "activate":
		return r.Activate(ctx, *model, *version)
	case "rollout-history":
		history, err := r.RolloutHistory(ctx, *model)
		if err != nil {
			return err
		}
		return emit(history)
	case "rollout":
		c := registry.RolloutCommand{Model: *model, Candidate: *version, Action: *action, Operation: *operation, Expected: *expected, Weight: *weight, Golden: *golden}
		if *action == "decide" {
			data, err := io.ReadAll(io.LimitReader(os.Stdin, 2<<20))
			if err != nil {
				return err
			}
			if err = json.Unmarshal(data, &c.Samples); err != nil {
				return err
			}
		}
		result, err := r.Rollout(ctx, c)
		if err != nil {
			return err
		}
		return emit(result)
	case "routes":
		routes, err := r.Routes(ctx)
		if err != nil {
			return err
		}
		return emit(routes)
	case "status", "wait":
		for {
			result, err := r.Status(ctx, *model, *version)
			if err != nil {
				return err
			}
			switch {
			case command == "status", result.Condition == "ready", result.Condition == "retired":
				return emit(result)
			case result.Condition == "failed":
				if err := emit(result); err != nil {
					return err
				}
				return errors.New("deployment failed")
			}
			select {
			case <-ctx.Done():
				return fmt.Errorf("deployment wait failed: %w", ctx.Err())
			case <-time.After(time.Second):
			}
		}
	default:
		return fmt.Errorf("unknown command %q", command)
	}
}
