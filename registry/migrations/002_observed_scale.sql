ALTER TABLE observed_deployments ADD COLUMN IF NOT EXISTS desired integer;
ALTER TABLE observed_deployments ADD COLUMN IF NOT EXISTS replica_owner text NOT NULL DEFAULT 'registry';
INSERT INTO relay_schema (version) VALUES (2) ON CONFLICT DO NOTHING;
