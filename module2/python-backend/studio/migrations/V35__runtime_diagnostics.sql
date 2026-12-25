ALTER TABLE studio_chat_message ADD COLUMN planning_metrics jsonb
 CHECK (planning_metrics IS NULL OR jsonb_typeof(planning_metrics)='object');

-- Manual retry starts a new Run on the same TaskRevision and has its own request receipt.
ALTER TABLE studio_agent_run ADD COLUMN request_message_id uuid REFERENCES studio_chat_message(id);
UPDATE studio_agent_run r SET request_message_id=m.id
 FROM studio_chat_message m JOIN studio_agent_task t ON t.chat_id=m.chat_id
 WHERE r.task_id=t.id AND r.id=CAST(CASE WHEN m.response->>'mode'='RETRY' THEN m.response->>'run_id' END AS uuid)
 AND r.revision=(m.response->>'revision')::integer;

ALTER TABLE studio_agent_step_attempt
 ADD COLUMN provider_kind text CHECK (provider_kind IN ('chat','embedding')),
 ADD COLUMN provider_model text CHECK (length(provider_model)<=160),
 ADD COLUMN provider_started_at timestamptz,
 ADD COLUMN provider_latency_ms double precision CHECK (provider_latency_ms>=0),
 ADD COLUMN provider_http_status integer CHECK (provider_http_status BETWEEN 100 AND 599);

CREATE INDEX studio_event_run_trace_idx ON studio_event_log(chat_id,(payload->>'run_id'),id)
 WHERE payload ? 'run_id';
CREATE INDEX studio_event_request_trace_idx ON studio_event_log(chat_id,(payload->>'message_id'),id)
 WHERE payload ? 'message_id';
CREATE INDEX studio_event_runtime_metrics_idx ON studio_event_log(chat_id,event_type,created_at)
 WHERE event_type IN ('run_claimed','candidate','failed');
CREATE INDEX studio_run_task_trace_idx ON studio_agent_run(task_id,created_at DESC,id DESC);
