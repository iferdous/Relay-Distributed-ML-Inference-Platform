ALTER TABLE stable_routes ADD COLUMN IF NOT EXISTS candidate text;
ALTER TABLE stable_routes ADD COLUMN IF NOT EXISTS candidate_bps integer NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS rollouts (
 model text PRIMARY KEY REFERENCES models(name),
 original text NOT NULL, candidate text NOT NULL, state text NOT NULL,
 opened_at timestamptz NOT NULL DEFAULT now(), changed_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(model,original) REFERENCES model_versions(model,version),
 FOREIGN KEY(model,candidate) REFERENCES model_versions(model,version),
 CHECK(original<>candidate)
);
CREATE TABLE IF NOT EXISTS rollout_operations (
 model text NOT NULL, operation text NOT NULL, request jsonb NOT NULL, result jsonb NOT NULL,
 recorded_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(model,operation)
);
INSERT INTO relay_schema(version) VALUES(3) ON CONFLICT DO NOTHING;
