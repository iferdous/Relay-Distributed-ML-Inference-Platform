// Package registry records immutable bundles, deployment intent and observed state.
package registry

import (
	"context"
	_ "embed"
	"errors"
	"fmt"
	"io"
	"time"

	"github.com/iferdous/Relay-Distributed-ML-Inference-Platform/cluster"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed migrations/001_registry.sql
var migration string

//go:embed migrations/002_observed_scale.sql
var observedScaleMigration string

//go:embed migrations/003_rollouts.sql
var rolloutMigration string

type Registry struct{ DB *pgxpool.Pool }

type RegisteredVersion struct {
	Model   string `json:"model"`
	Version string `json:"version"`
	Digest  string `json:"digest"`
}

type Intent struct {
	RegisteredVersion
	Generation int64  `json:"generation"`
	Replicas   int    `json:"replicas"`
	Retired    bool   `json:"retired"`
	Retained   bool   `json:"retained"`
	Actor      string `json:"actor"`
}

type Status struct {
	Intent
	ObservedGeneration int64      `json:"observed_generation"`
	DesiredReplicas    int        `json:"desired_replicas"`
	ReplicaOwner       string     `json:"replica_owner"`
	Ready              int        `json:"ready"`
	Pending            int        `json:"pending"`
	Condition          string     `json:"condition"`
	Detail             string     `json:"detail"`
	ObservedAt         *time.Time `json:"observed_at"`
	Stable             bool       `json:"stable"`
	Revision           int64      `json:"revision"`
}

func Open(ctx context.Context, dsn string) (*Registry, error) {
	if dsn == "" {
		return nil, errors.New("registry database URL is required")
	}
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		return nil, err
	}
	if err = pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, err
	}
	return &Registry{DB: pool}, nil
}

func (r *Registry) Migrate(ctx context.Context) error {
	return pgx.BeginFunc(ctx, r.DB, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(6062026)"); err != nil {
			return err
		}
		for _, script := range []string{migration, observedScaleMigration, rolloutMigration} {
			if _, err := tx.Exec(ctx, script); err != nil {
				return err
			}
		}
		return nil
	})
}

func (r *Registry) Register(ctx context.Context, store ArtifactStore, model, version string, source io.Reader) (RegisteredVersion, error) {
	if !(cluster.Route{Model: model, Version: version, Schema: 1, Width: 128}).Valid() {
		return RegisteredVersion{}, errors.New("unsupported model or release version")
	}
	file, digest, size, err := spool(source, "")
	if err != nil {
		return RegisteredVersion{}, err
	}
	defer removeSpool(file)
	manifest, raw, err := inspect(file, "")
	if err != nil {
		return RegisteredVersion{}, err
	}
	if manifest.Model != model {
		return RegisteredVersion{}, errors.New("model and bundle adapter differ")
	}
	out := RegisteredVersion{Model: model, Version: version, Digest: digest}
	// Return before uploading conflicting bytes for a known version. The
	// transaction repeats the check to cover concurrent registrars.
	var prior string
	err = r.DB.QueryRow(ctx, "SELECT digest FROM model_versions WHERE model=$1 AND version=$2", model, version).Scan(&prior)
	switch {
	case err == nil:
		if prior != digest {
			return RegisteredVersion{}, errors.New("immutable model version already has different bytes")
		}
		return out, nil
	case !errors.Is(err, pgx.ErrNoRows):
		return RegisteredVersion{}, err
	}
	if err = store.Put(ctx, digest, file, size); err != nil {
		return RegisteredVersion{}, err
	}
	err = pgx.BeginFunc(ctx, r.DB, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, "INSERT INTO models(name,adapter) VALUES($1,$1) ON CONFLICT DO NOTHING", model); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, "INSERT INTO model_versions(model,version,digest,manifest) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
			model, version, digest, raw); err != nil {
			return err
		}
		if err := tx.QueryRow(ctx, "SELECT digest FROM model_versions WHERE model=$1 AND version=$2", model, version).Scan(&prior); err != nil {
			return err
		}
		if prior != digest {
			return errors.New("immutable model version already has different bytes")
		}
		return nil
	})
	return out, err
}

func (r *Registry) Deploy(ctx context.Context, model, version, actor string, replicas int, retire bool) (Intent, error) {
	var out Intent
	if replicas < 0 || replicas > 8 || actor == "" || len(actor) > 128 || (!retire && replicas == 0) {
		return out, errors.New("deploy requires 1–8 replicas and a bounded operator identity")
	}
	err := pgx.BeginFunc(ctx, r.DB, func(tx pgx.Tx) error {
		if err := lockModel(ctx, tx, model); err != nil {
			return err
		}
		out.Model, out.Version = model, version
		if err := tx.QueryRow(ctx, "SELECT digest FROM model_versions WHERE model=$1 AND version=$2", model, version).Scan(&out.Digest); err != nil {
			return err
		}
		err := tx.QueryRow(ctx, `SELECT generation,replicas,retired,retained,actor FROM deployment_intents
			WHERE model=$1 AND version=$2 FOR UPDATE`, model, version).Scan(&out.Generation, &out.Replicas, &out.Retired, &out.Retained, &out.Actor)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		if retire {
			var stable bool
			if err := tx.QueryRow(ctx, "SELECT EXISTS(SELECT 1 FROM stable_routes WHERE model=$1 AND version=$2)", model, version).Scan(&stable); err != nil {
				return err
			}
			protected, err := rolloutProtected(ctx, tx, model, version)
			if err != nil {
				return err
			}
			if stable || out.Retained || protected {
				return errors.New("stable and retained versions are protected")
			}
		}
		if out.Generation > 0 && out.Replicas == replicas && out.Retired == retire {
			return nil
		}
		out.Generation++
		out.Replicas, out.Retired, out.Actor = replicas, retire, actor
		_, err = tx.Exec(ctx, `INSERT INTO deployment_intents (model,version,generation,replicas,retired,actor)
			VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (model,version) DO UPDATE
			SET generation=$3,replicas=$4,retired=$5,actor=$6,changed_at=now()`,
			model, version, out.Generation, replicas, retire, actor)
		return err
	})
	return out, err
}

func lockModel(ctx context.Context, tx pgx.Tx, model string) error {
	var name string
	return tx.QueryRow(ctx, "SELECT name FROM models WHERE name=$1 FOR UPDATE", model).Scan(&name)
}

func (r *Registry) Activate(ctx context.Context, model, version string) error {
	return pgx.BeginFunc(ctx, r.DB, func(tx pgx.Tx) error {
		if err := lockModel(ctx, tx, model); err != nil {
			return err
		}
		blocked, err := rolloutProtected(ctx, tx, model, "")
		if err != nil {
			return err
		}
		if blocked {
			return errors.New("use the active rollout to change stable traffic")
		}
		var ready bool
		if err := tx.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM deployment_intents i JOIN observed_deployments o USING(model,version)
			WHERE i.model=$1 AND i.version=$2 AND NOT i.retired AND i.generation=o.generation
			AND o.ready>0 AND o.observed_at>now()-interval '15 seconds')`, model, version).Scan(&ready); err != nil {
			return err
		}
		if !ready {
			return errors.New("version has no recently observed ready workers")
		}
		if _, err := tx.Exec(ctx, `UPDATE deployment_intents SET retained=true WHERE model=$1 AND version<>$2
			AND version=(SELECT version FROM stable_routes WHERE model=$1)`, model, version); err != nil {
			return err
		}
		_, err = tx.Exec(ctx, `INSERT INTO stable_routes(model,version) VALUES($1,$2) ON CONFLICT(model)
			DO UPDATE SET version=$2,revision=nextval('relay_route_revision'),changed_at=now()
			WHERE stable_routes.version<>$2`, model, version)
		return err
	})
}

func (r *Registry) Intents(ctx context.Context) ([]Intent, error) {
	rows, err := r.DB.Query(ctx, `SELECT i.model,i.version,v.digest,i.generation,i.replicas,i.retired,i.retained,i.actor
		FROM deployment_intents i JOIN model_versions v USING(model,version) ORDER BY 1,2`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var list []Intent
	for rows.Next() {
		var i Intent
		if err := rows.Scan(&i.Model, &i.Version, &i.Digest, &i.Generation, &i.Replicas, &i.Retired, &i.Retained, &i.Actor); err != nil {
			return nil, err
		}
		list = append(list, i)
	}
	return list, rows.Err()
}

func (r *Registry) Status(ctx context.Context, model, version string) (Status, error) {
	var s Status
	err := r.DB.QueryRow(ctx, `SELECT v.model,v.version,v.digest,coalesce(i.generation,0),coalesce(i.replicas,0),coalesce(i.retired,false),
		coalesce(i.retained,false),coalesce(i.actor,''),coalesce(o.generation,0),coalesce(o.ready,0),coalesce(o.pending,i.replicas,0),
		CASE WHEN o.generation=i.generation THEN o.condition WHEN i.generation IS NOT NULL THEN 'pending' ELSE 'registered' END,
		coalesce(o.detail,''),o.observed_at,rt.version IS NOT NULL,coalesce(rt.revision,0),
		coalesce(o.desired,i.replicas,0),coalesce(o.replica_owner,'registry')
		FROM model_versions v LEFT JOIN deployment_intents i USING(model,version) LEFT JOIN observed_deployments o USING(model,version)
		LEFT JOIN stable_routes rt ON rt.model=v.model AND rt.version=v.version WHERE v.model=$1 AND v.version=$2`, model, version).
		Scan(&s.Model, &s.Version, &s.Digest, &s.Generation, &s.Replicas, &s.Retired, &s.Retained, &s.Actor, &s.ObservedGeneration,
			&s.Ready, &s.Pending, &s.Condition, &s.Detail, &s.ObservedAt, &s.Stable, &s.Revision, &s.DesiredReplicas, &s.ReplicaOwner)
	if errors.Is(err, pgx.ErrNoRows) {
		return s, fmt.Errorf("unknown version %s/%s", model, version)
	}
	return s, err
}

func (r *Registry) Routes(ctx context.Context) ([]cluster.Route, error) {
	rows, err := r.DB.Query(ctx, `SELECT s.model,s.version,v.schema_revision,(v.manifest->'runtime'->>'max_sequence_tokens')::integer,s.revision,coalesce(s.candidate,''),s.candidate_bps
		FROM stable_routes s JOIN model_versions v USING(model,version) ORDER BY s.model`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := make([]cluster.Route, 0, 2)
	for rows.Next() {
		var route cluster.Route
		if err := rows.Scan(&route.Model, &route.Version, &route.Schema, &route.Width, &route.Revision, &route.Candidate, &route.CandidateBPS); err != nil {
			return nil, err
		}
		list = append(list, route)
	}
	return list, rows.Err()
}
