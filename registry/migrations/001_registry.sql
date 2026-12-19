CREATE TABLE IF NOT EXISTS relay_schema (
    version integer PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS models (
    name text PRIMARY KEY,
    adapter text NOT NULL,
    lifecycle text NOT NULL DEFAULT 'active'
);
CREATE TABLE IF NOT EXISTS model_versions (
    model text NOT NULL REFERENCES models(name),
    version text NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
    manifest jsonb NOT NULL,
    schema_revision integer NOT NULL DEFAULT 1,
    profile jsonb NOT NULL DEFAULT '{"cpu":"2","memory":"1536Mi","slots":2}'::jsonb,
    registered_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (model, version)
);
CREATE TABLE IF NOT EXISTS deployment_intents (
    model text NOT NULL,
    version text NOT NULL,
    generation bigint NOT NULL,
    replicas integer NOT NULL CHECK (replicas BETWEEN 0 AND 8),
    retired boolean NOT NULL DEFAULT false,
    retained boolean NOT NULL DEFAULT false,
    actor text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (model, version),
    FOREIGN KEY (model, version) REFERENCES model_versions(model, version)
);
CREATE TABLE IF NOT EXISTS observed_deployments (
    model text NOT NULL,
    version text NOT NULL,
    generation bigint NOT NULL,
    ready integer NOT NULL,
    pending integer NOT NULL,
    condition text NOT NULL,
    detail text NOT NULL DEFAULT '',
    observed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (model, version),
    FOREIGN KEY (model, version) REFERENCES deployment_intents(model, version)
);
CREATE SEQUENCE IF NOT EXISTS relay_route_revision;
CREATE TABLE IF NOT EXISTS stable_routes (
    model text PRIMARY KEY,
    version text NOT NULL,
    revision bigint NOT NULL DEFAULT nextval('relay_route_revision'),
    changed_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (model, version) REFERENCES model_versions(model, version)
);
INSERT INTO relay_schema (version) VALUES (1) ON CONFLICT DO NOTHING;
