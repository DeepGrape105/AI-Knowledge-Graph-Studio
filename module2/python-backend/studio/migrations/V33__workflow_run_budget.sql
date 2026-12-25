CREATE TABLE studio_run_budget (
 run_id uuid PRIMARY KEY REFERENCES studio_agent_run(id),
 max_model_calls integer NOT NULL CHECK (max_model_calls >= 0),
 max_tool_calls integer NOT NULL CHECK (max_tool_calls >= 0),
 max_tokens bigint NOT NULL CHECK (max_tokens >= 0),
 model_calls integer NOT NULL CHECK (model_calls >= 0),
 tool_calls integer NOT NULL DEFAULT 0 CHECK (tool_calls >= 0),
 charged_tokens bigint NOT NULL CHECK (charged_tokens >= 0)
);

ALTER TABLE studio_agent_step_attempt
 ALTER COLUMN total_tokens TYPE bigint,
 ADD COLUMN reserved_tokens bigint CHECK (reserved_tokens >= 0),
 ADD COLUMN budget_state text CHECK (budget_state IN ('RESERVED','SETTLED','UNKNOWN')),
 ADD COLUMN tool_requests integer NOT NULL DEFAULT 0 CHECK (tool_requests IN (0,1)),
 ADD CHECK ((budget_state IS NULL) = (reserved_tokens IS NULL)),
 ADD CHECK (reserved_tokens IS NULL OR model_requests=1);

CREATE UNIQUE INDEX studio_step_tool_charge_idx ON studio_agent_step_attempt(run_id,step_id) WHERE tool_requests=1;
CREATE INDEX studio_step_attempt_run_idx ON studio_agent_step_attempt(run_id);
