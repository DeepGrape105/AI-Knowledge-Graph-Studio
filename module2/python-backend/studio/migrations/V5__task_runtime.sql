-- Durable execution identity, leases and replayable owner-scoped events.
CREATE TABLE v1_runtime_task (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 workflow_type varchar(16) NOT NULL CHECK(workflow_type IN ('EXPLORATION','DOCUMENT')),
 agent_run_id uuid,
 document_id uuid,
 status varchar(24) NOT NULL CHECK(status IN
  ('QUEUED','RUNNING','WAITING_USER','RETRY_WAIT','CANDIDATES_READY','CANCELLED','FAILED','TIMED_OUT')),
 phase varchar(64) NOT NULL DEFAULT 'QUEUED',
 attempt integer NOT NULL DEFAULT 0 CHECK(attempt >= 0),
 max_attempts integer NOT NULL DEFAULT 3 CHECK(max_attempts BETWEEN 1 AND 10),
 lease_generation bigint NOT NULL DEFAULT 0 CHECK(lease_generation >= 0),
 lease_owner uuid,
 lease_until timestamptz,
 next_run_at timestamptz NOT NULL DEFAULT now(),
 cancel_requested boolean NOT NULL DEFAULT false,
 error_code varchar(64),
 error_summary varchar(500),
 checkpoint_fingerprint char(64),
 result_change_set_id uuid,
 next_event_seq bigint NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT now(),
 started_at timestamptz,
 completed_at timestamptz,
 updated_at timestamptz NOT NULL DEFAULT now(),
 CHECK((workflow_type='EXPLORATION' AND agent_run_id=id AND document_id IS NULL)
    OR (workflow_type='DOCUMENT' AND document_id=id AND agent_run_id IS NULL)),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id),
 FOREIGN KEY(agent_run_id,owner_user_id) REFERENCES v1_agent_run(id,owner_user_id),
 FOREIGN KEY(document_id,owner_user_id) REFERENCES v1_document_import(id,owner_user_id),
 FOREIGN KEY(result_change_set_id) REFERENCES v1_graph_change_set(id)
);
CREATE INDEX idx_v1_runtime_ready ON v1_runtime_task(next_run_at,created_at)
 WHERE status IN ('QUEUED','RETRY_WAIT','RUNNING');
CREATE INDEX idx_v1_runtime_owner_graph ON v1_runtime_task(owner_user_id,graph_id,created_at DESC);

CREATE TABLE v1_runtime_event (
 task_id uuid NOT NULL REFERENCES v1_runtime_task(id),
 sequence_no bigint NOT NULL CHECK(sequence_no > 0),
 owner_user_id uuid NOT NULL,
 graph_id uuid NOT NULL,
 attempt integer NOT NULL CHECK(attempt >= 0),
 event_type varchar(40) NOT NULL,
 phase varchar(64) NOT NULL,
 payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(payload)='object'),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(task_id,sequence_no),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_runtime_event_owner ON v1_runtime_event(owner_user_id,graph_id,task_id,sequence_no);

-- Preserve exploration observations from previous attempts; only the current attempt enters model context.
ALTER TABLE v1_agent_tool_observation ADD COLUMN attempt integer NOT NULL DEFAULT 1 CHECK(attempt > 0);
ALTER TABLE v1_agent_tool_observation DROP CONSTRAINT v1_agent_tool_observation_run_id_tool_call_id_key;
ALTER TABLE v1_agent_tool_observation DROP CONSTRAINT v1_agent_tool_observation_run_id_sequence_no_key;
ALTER TABLE v1_agent_tool_observation ADD UNIQUE(run_id,attempt,tool_call_id);
ALTER TABLE v1_agent_tool_observation ADD UNIQUE(run_id,attempt,sequence_no);
