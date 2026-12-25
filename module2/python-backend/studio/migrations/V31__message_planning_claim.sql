CREATE TABLE studio_message_planning_claim (
 chat_id uuid NOT NULL REFERENCES studio_chat(id),
 request_id uuid NOT NULL,
 fingerprint char(64) NOT NULL,
 lease_token uuid NOT NULL,
 lease_until timestamptz NOT NULL,
 PRIMARY KEY (chat_id, request_id)
);

ALTER TABLE studio_task_revision ADD COLUMN dependency_results jsonb NOT NULL DEFAULT '[]'::jsonb
 CHECK (jsonb_typeof(dependency_results) = 'array');
