CREATE TABLE studio_debug_call (
 id uuid PRIMARY KEY,
 chat_id uuid NOT NULL REFERENCES studio_chat(id) ON DELETE CASCADE,
 request_id uuid NOT NULL,
 run_id uuid,
 step_id uuid,
 attempt_no integer NOT NULL,
 started_at timestamptz NOT NULL,
 duration_ms double precision NOT NULL,
 model text,
 http_status integer,
 error_code text,
 payload jsonb NOT NULL
);
CREATE INDEX studio_debug_lookup ON studio_debug_call(chat_id,request_id,run_id);
CREATE INDEX studio_debug_time ON studio_debug_call(started_at);
