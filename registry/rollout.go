package registry

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/jackc/pgx/v5"
	"regexp"
	"time"
)

type RolloutCommand struct {
	Model, Candidate, Action, Operation string
	Expected                            int64
	Weight                              int
	Golden                              bool
	Samples                             []CanarySample
}
type RolloutResult struct {
	Model, Original, Candidate, State, Operation, Reason string
	Revision                                             int64
	Weight                                               int
	At                                                   time.Time
	Policy                                               string
	Decision                                             Decision
}

var opName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$`)

func rolloutProtected(ctx context.Context, tx pgx.Tx, model, version string) (bool, error) {
	var ok bool
	err := tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM rollouts WHERE model=$1 AND state<>'finished' AND ($2='' OR original=$2 OR candidate=$2))`, model, version).Scan(&ok)
	return ok, err
}
func (r *Registry) Rollout(ctx context.Context, c RolloutCommand) (RolloutResult, error) {
	var out RolloutResult
	payload, err := json.Marshal(c)
	if err != nil {
		return out, err
	}
	if !opName.MatchString(c.Operation) || c.Expected < 1 {
		return out, errors.New("operation ID and expected route revision required")
	}
	err = pgx.BeginFunc(ctx, r.DB, func(tx pgx.Tx) error {
		if err := lockModel(ctx, tx, c.Model); err != nil {
			return err
		}
		var replay []byte
		var same bool
		err := tx.QueryRow(ctx, "SELECT request=$3::jsonb,result FROM rollout_operations WHERE model=$1 AND operation=$2", c.Model, c.Operation, payload).Scan(&same, &replay)
		if err == nil {
			if !same {
				return errors.New("operation ID conflicts with recorded command")
			}
			return json.Unmarshal(replay, &out)
		}
		if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		var stable string
		var revision int64
		var now time.Time
		if err = tx.QueryRow(ctx, "SELECT version,revision,clock_timestamp() FROM stable_routes WHERE model=$1", c.Model).Scan(&stable, &revision, &now); err != nil {
			return err
		}
		if revision != c.Expected {
			return errors.New("stale expected revision")
		}
		out = RolloutResult{Model: c.Model, Operation: c.Operation, At: now, Policy: "paired-v1"}
		var changed time.Time
		err = tx.QueryRow(ctx, "SELECT original,candidate,state,changed_at FROM rollouts WHERE model=$1", c.Model).Scan(&out.Original, &out.Candidate, &out.State, &changed)
		if err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		ready := func(version string) (bool, error) {
			var ok bool
			err := tx.QueryRow(ctx, `SELECT EXISTS(SELECT 1 FROM observed_deployments o JOIN deployment_intents i USING(model,version) WHERE o.model=$1 AND o.version=$2 AND o.generation=i.generation AND NOT i.retired AND o.ready>0 AND o.observed_at>now()-interval '15 seconds')`, c.Model, version).Scan(&ok)
			return ok, err
		}
		newStable := stable
		switch c.Action {
		case "prepare":
			if out.State != "" && out.State != "finished" {
				return errors.New("another rollout owns the model")
			}
			if c.Candidate == stable {
				return errors.New("candidate already stable")
			}
			var compatible bool
			if err = tx.QueryRow(ctx, `SELECT s.schema_revision=c.schema_revision AND s.manifest->'runtime'->'max_sequence_tokens'=c.manifest->'runtime'->'max_sequence_tokens' FROM model_versions s JOIN model_versions c ON c.model=s.model WHERE s.model=$1 AND s.version=$2 AND c.version=$3`, c.Model, stable, c.Candidate).Scan(&compatible); err != nil {
				return err
			}
			if !compatible {
				return errors.New("incompatible candidate contract")
			}
			out.Original, out.Candidate, out.State, out.Reason = stable, c.Candidate, "preparing", "candidate at zero exposure"
		case "observe":
			if (out.State != "preparing" && out.State != "held") || c.Weight < 1 || c.Weight >= 10000 || !c.Golden {
				return errors.New("observe requires preparation, private golden check and 1-9999 basis points")
			}
			for _, v := range []string{stable, out.Candidate} {
				ok, err := ready(v)
				if err != nil {
					return err
				}
				if !ok {
					return errors.New("both pools must be warm")
				}
			}
			out.State, out.Weight, out.Reason = "observing", c.Weight, "private golden check passed"
		case "decide":
			if out.State != "observing" {
				return errors.New("no open observation")
			}
			decision, err := evaluate(c.Samples, revision, out.Original, out.Candidate, changed, now)
			if err != nil {
				return err
			}
			if decision.State == "promoted" {
				for _, v := range []string{out.Original, out.Candidate} {
					ok, err := ready(v)
					if err != nil {
						return err
					}
					if !ok {
						decision.State, decision.Reason = "held", "insufficient warm capacity"
					}
				}
			}
			out.Decision, out.State, out.Reason = decision, decision.State, decision.Reason
			if out.State == "promoted" {
				newStable = out.Candidate
			}
		case "rollback":
			if out.State == "finished" || out.State == "" || out.State == "rolled_back" {
				return errors.New("no rollback target")
			}
			newStable = out.Original
			out.State, out.Reason = "rolled_back", "operator rollback"
		case "finish":
			if (out.State != "promoted" && out.State != "rolled_back") || now.Sub(changed) < 2*time.Minute {
				return errors.New("keep both releases for at least two minutes after decision")
			}
			out.State, out.Reason = "finished", "warm rollback retention released"
		default:
			return errors.New("unknown rollout action")
		}
		var active any
		if out.Weight > 0 {
			active = out.Candidate
		}
		err = tx.QueryRow(ctx, `UPDATE stable_routes SET version=$2,candidate=$3,candidate_bps=$4,revision=nextval('relay_route_revision'),changed_at=$5 WHERE model=$1 RETURNING revision`, c.Model, newStable, active, out.Weight, now).Scan(&out.Revision)
		if err != nil {
			return err
		}
		_, err = tx.Exec(ctx, `INSERT INTO rollouts(model,original,candidate,state,opened_at,changed_at) VALUES($1,$2,$3,$4,$5,$5) ON CONFLICT(model) DO UPDATE SET original=$2,candidate=$3,state=$4,changed_at=$5,opened_at=CASE WHEN $4='preparing' THEN $5 ELSE rollouts.opened_at END`, c.Model, out.Original, out.Candidate, out.State, now)
		if err != nil {
			return err
		}
		data, err := json.Marshal(out)
		if err != nil {
			return err
		}
		_, err = tx.Exec(ctx, "INSERT INTO rollout_operations(model,operation,request,result) VALUES($1,$2,$3,$4)", c.Model, c.Operation, payload, data)
		return err
	})
	return out, err
}
func (r *Registry) RolloutHistory(ctx context.Context, model string) (json.RawMessage, error) {
	var data json.RawMessage
	err := r.DB.QueryRow(ctx, "SELECT coalesce(jsonb_agg(result ORDER BY recorded_at),'[]') FROM rollout_operations WHERE model=$1", model).Scan(&data)
	return data, err
}

// Hold abandoned observations even when the external traffic observer exits.
// Revision checks make a concurrent operator decision win without stale writes.
func (r *Registry) expireObservations(ctx context.Context) error {
	rows, err := r.DB.Query(ctx, `SELECT r.model,s.revision FROM rollouts r JOIN stable_routes s USING(model)
 WHERE state='observing' AND r.changed_at < now()-interval '10 minutes'`)
	if err != nil {
		return err
	}
	var commands []RolloutCommand
	for rows.Next() {
		var c RolloutCommand
		if err := rows.Scan(&c.Model, &c.Expected); err != nil {
			rows.Close()
			return err
		}
		c.Operation = fmt.Sprintf("lease-expired-%d", c.Expected)
		c.Action = "decide"
		commands = append(commands, c)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return err
	}
	for _, c := range commands {
		if _, err := r.Rollout(ctx, c); err != nil {
			return err
		}
	}
	return nil
}
