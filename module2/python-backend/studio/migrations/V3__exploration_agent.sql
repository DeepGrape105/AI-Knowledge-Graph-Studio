-- Persistent, owner-scoped lifecycle for keyword exploration. The Agent never writes formal knowledge directly.
CREATE TABLE IF NOT EXISTS v1_agent_run (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 client_request_id uuid NOT NULL,
 entry_point varchar(24) NOT NULL CHECK(entry_point IN ('NEW_CONCEPT','EXPAND_CONCEPT')),
 source_concept_id uuid,
 query text NOT NULL CHECK(length(btrim(query)) > 0),
 request_fingerprint varchar(64) NOT NULL,
 status varchar(32) NOT NULL CHECK(status IN (
   'CREATED','EXPLORING','TOOL_RUNNING','VALIDATING','WAITING_CLARIFICATION',
   'CANDIDATES_READY','FAILED','CANCELLED','TIMED_OUT')),
 step varchar(40) NOT NULL,
 provider varchar(32) NOT NULL,
 model varchar(128) NOT NULL,
 base_knowledge_revision bigint NOT NULL CHECK(base_knowledge_revision >= 0),
 change_set_id uuid,
 clarification jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(clarification)='object'),
 clarification_answer text,
 error_code varchar(64),
 error_summary text,
 cancel_requested boolean NOT NULL DEFAULT false,
 attempt integer NOT NULL DEFAULT 1 CHECK(attempt > 0),
 rounds_used integer NOT NULL DEFAULT 0 CHECK(rounds_used >= 0),
 tool_calls_used integer NOT NULL DEFAULT 0 CHECK(tool_calls_used >= 0),
 input_tokens bigint NOT NULL DEFAULT 0 CHECK(input_tokens >= 0),
 output_tokens bigint NOT NULL DEFAULT 0 CHECK(output_tokens >= 0),
 total_tokens bigint NOT NULL DEFAULT 0 CHECK(total_tokens >= 0),
 estimated_cost_usd numeric(14,6),
 started_at timestamptz,
 completed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id),
 FOREIGN KEY(graph_id,source_concept_id) REFERENCES v1_concept(graph_id,id),
 FOREIGN KEY(change_set_id) REFERENCES v1_graph_change_set(id),
 UNIQUE(owner_user_id,graph_id,client_request_id),
 CONSTRAINT uq_v1_agent_run_owner UNIQUE(id,owner_user_id)
);
CREATE INDEX IF NOT EXISTS idx_v1_agent_run_graph ON v1_agent_run(owner_user_id,graph_id,created_at DESC);
CREATE INDEX IF NOT EXISTS idx_v1_agent_run_active ON v1_agent_run(status,updated_at)
 WHERE status IN ('CREATED','EXPLORING','TOOL_RUNNING','VALIDATING');

CREATE TABLE IF NOT EXISTS v1_agent_tool_observation (
 id uuid PRIMARY KEY,
 run_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 sequence_no integer NOT NULL CHECK(sequence_no >= 0),
 tool_call_id varchar(160) NOT NULL,
 tool_name varchar(64) NOT NULL,
 status varchar(16) NOT NULL CHECK(status IN ('SUCCEEDED','EMPTY','FAILED','TIMED_OUT')),
 arguments jsonb NOT NULL CHECK(jsonb_typeof(arguments)='object'),
 observation jsonb NOT NULL CHECK(jsonb_typeof(observation)='object'),
 source_refs jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(source_refs)='array'),
 duration_ms bigint NOT NULL CHECK(duration_ms >= 0),
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(run_id,owner_user_id) REFERENCES v1_agent_run(id,owner_user_id),
 UNIQUE(run_id,tool_call_id),
 UNIQUE(run_id,sequence_no)
);
CREATE INDEX IF NOT EXISTS idx_v1_agent_observation_run ON v1_agent_tool_observation(run_id,sequence_no);
