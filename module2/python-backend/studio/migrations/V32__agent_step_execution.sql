ALTER TABLE studio_agent_run
 ADD COLUMN claim_count bigint NOT NULL DEFAULT 0 CHECK (claim_count >= 0),
 ADD COLUMN takeover_count integer NOT NULL DEFAULT 0 CHECK (takeover_count >= 0);

-- V31 only retained the count since the last voluntary yield or steer.
UPDATE studio_agent_run SET claim_count=attempts, takeover_count=greatest(attempts-1, 0);

CREATE TABLE studio_agent_step (
 id uuid PRIMARY KEY,
 task_id uuid NOT NULL,
 revision integer NOT NULL,
 step_key text NOT NULL,
 input_hash char(64) NOT NULL,
 document_id uuid,
 chunk_id uuid,
 status text NOT NULL CHECK (status IN ('PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED')),
 attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
 last_attempt_no integer NOT NULL DEFAULT 0 CHECK (last_attempt_no >= 0),
 result jsonb CHECK (result IS NULL OR jsonb_typeof(result)='object'),
 error_code text,
 next_attempt_at timestamptz,
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE (task_id,revision,step_key,input_hash),
 FOREIGN KEY (task_id,revision) REFERENCES studio_task_revision(task_id,number),
 FOREIGN KEY (document_id,chunk_id) REFERENCES v1_document_chunk(document_id,id) ON DELETE CASCADE,
 CHECK ((document_id IS NULL) = (chunk_id IS NULL)),
 CHECK ((status='SUCCEEDED') = (result IS NOT NULL)),
 CHECK ((status='RETRY_WAIT') = (next_attempt_at IS NOT NULL))
);
CREATE INDEX studio_agent_step_chunk_idx ON studio_agent_step(document_id,chunk_id) WHERE chunk_id IS NOT NULL;

CREATE TABLE studio_agent_step_attempt (
 step_id uuid NOT NULL REFERENCES studio_agent_step(id) ON DELETE CASCADE,
 attempt_no integer NOT NULL CHECK (attempt_no > 0),
 run_id uuid NOT NULL REFERENCES studio_agent_run(id),
 generation bigint NOT NULL CHECK (generation > 0),
 lease_owner uuid NOT NULL,
 status text NOT NULL CHECK (status IN ('RUNNING','SUCCEEDED','FAILED','ABANDONED','DEFERRED')),
 error_code text,
 model_requests integer NOT NULL DEFAULT 0 CHECK (model_requests BETWEEN 0 AND 1),
 total_tokens integer CHECK (total_tokens >= 0),
 tokens_estimated boolean,
 started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 finished_at timestamptz,
 PRIMARY KEY (step_id,attempt_no),
 CHECK ((status='RUNNING') = (finished_at IS NULL)),
 CHECK ((total_tokens IS NULL) = (tokens_estimated IS NULL))
);
CREATE UNIQUE INDEX studio_step_open_attempt_idx ON studio_agent_step_attempt(step_id) WHERE status='RUNNING';
CREATE UNIQUE INDEX studio_step_success_attempt_idx ON studio_agent_step_attempt(step_id) WHERE status='SUCCEEDED';
CREATE INDEX studio_run_open_attempt_idx ON studio_agent_step_attempt(run_id,generation) WHERE status='RUNNING';
