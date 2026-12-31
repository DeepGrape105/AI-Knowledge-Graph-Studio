-- Preserve the original task revision and cumulative budget across graph changes.
ALTER TABLE studio_agent_run
 ADD COLUMN refreshed_graph_revision bigint CHECK (refreshed_graph_revision >= 0),
 ADD COLUMN graph_refresh_count integer NOT NULL DEFAULT 0 CHECK (graph_refresh_count >= 0);
