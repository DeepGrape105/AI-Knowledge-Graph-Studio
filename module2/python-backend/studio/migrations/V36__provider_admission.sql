CREATE TABLE studio_provider_scope (
    scope text PRIMARY KEY,
    concurrency_limit integer NOT NULL CHECK (concurrency_limit > 0),
    rpm double precision NOT NULL CHECK (rpm > 0),
    tpm double precision NOT NULL CHECK (tpm > 0),
    request_capacity integer NOT NULL CHECK (request_capacity > 0),
    token_capacity bigint NOT NULL CHECK (token_capacity > 0),
    requests_left double precision NOT NULL,
    tokens_left double precision NOT NULL,
    refreshed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    cooldown_until timestamptz
);

CREATE TABLE studio_provider_permit (
    id uuid PRIMARY KEY,
    scope text NOT NULL REFERENCES studio_provider_scope,
    owner_id uuid NOT NULL,
    run_id uuid,
    generation integer,
    step_id uuid,
    attempt_no integer,
    reserved_tokens bigint NOT NULL CHECK (reserved_tokens > 0),
    actual_tokens bigint CHECK (actual_tokens > 0),
    acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL,
    released_at timestamptz,
    http_status integer,
    expired boolean NOT NULL DEFAULT false,
    UNIQUE(step_id,attempt_no)
);
CREATE INDEX studio_provider_live ON studio_provider_permit(scope,expires_at) WHERE released_at IS NULL;
CREATE INDEX studio_provider_run ON studio_provider_permit(run_id);

CREATE TABLE studio_provider_decision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope text NOT NULL REFERENCES studio_provider_scope,
    run_id uuid,
    step_id uuid,
    request_id uuid,
    decided_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    reason text,
    retry_at timestamptz,
    lock_ms double precision NOT NULL,
    admission_ms double precision NOT NULL
);
CREATE INDEX studio_provider_decision_run ON studio_provider_decision(run_id,step_id,decided_at);
CREATE INDEX studio_provider_decision_request ON studio_provider_decision(request_id);

