-- Keep model usage and call history when a changed extraction pipeline invalidates chunks.
CREATE TABLE v1_document_model_call_archive (
 id uuid PRIMARY KEY,
 document_id uuid NOT NULL REFERENCES v1_document_import(id),
 original_chunk_id uuid NOT NULL,
 attempt integer NOT NULL,
 provider varchar(32) NOT NULL,
 model varchar(128) NOT NULL,
 status varchar(16) NOT NULL,
 input_tokens bigint NOT NULL CHECK(input_tokens >= 0),
 output_tokens bigint NOT NULL CHECK(output_tokens >= 0),
 total_tokens bigint NOT NULL CHECK(total_tokens >= 0),
 estimated_cost_usd numeric(14,6),
 duration_ms bigint NOT NULL CHECK(duration_ms >= 0),
 error_code varchar(64),
 created_at timestamptz NOT NULL,
 archived_at timestamptz NOT NULL DEFAULT now(),
 pipeline_fingerprint varchar(128) NOT NULL
);
CREATE INDEX idx_v1_document_call_archive ON v1_document_model_call_archive(document_id,created_at);
