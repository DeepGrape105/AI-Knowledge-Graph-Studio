-- Durable document ingestion and extraction. Formal graph facts still enter only through GraphChangeSet.
CREATE TABLE v1_document_import (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 source_document_id uuid NOT NULL,
 client_request_id uuid NOT NULL,
 content_sha256 char(64) NOT NULL,
 original_filename text NOT NULL,
 media_type varchar(96) NOT NULL,
 document_format varchar(16) NOT NULL CHECK(document_format IN ('TXT','MARKDOWN','PDF')),
 byte_size bigint NOT NULL CHECK(byte_size > 0),
 raw_content bytea NOT NULL,
 parsed_text text,
 parsed_metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(parsed_metadata)='object'),
 aggregate_result jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(aggregate_result)='object'),
 status varchar(32) NOT NULL CHECK(status IN (
   'RECEIVED','PARSING','CHUNKING','EXTRACTING','NORMALIZING','VALIDATING_EVIDENCE',
   'CANDIDATES_READY','FAILED','CANCELLED','TIMED_OUT')),
 provider varchar(32) NOT NULL,
 model varchar(128) NOT NULL,
 base_knowledge_revision bigint NOT NULL CHECK(base_knowledge_revision >= 0),
 change_set_id uuid,
 total_chunks integer NOT NULL DEFAULT 0 CHECK(total_chunks >= 0),
 completed_chunks integer NOT NULL DEFAULT 0 CHECK(completed_chunks >= 0),
 failed_chunks integer NOT NULL DEFAULT 0 CHECK(failed_chunks >= 0),
 input_tokens bigint NOT NULL DEFAULT 0 CHECK(input_tokens >= 0),
 output_tokens bigint NOT NULL DEFAULT 0 CHECK(output_tokens >= 0),
 total_tokens bigint NOT NULL DEFAULT 0 CHECK(total_tokens >= 0),
 estimated_cost_usd numeric(14,6),
 cancel_requested boolean NOT NULL DEFAULT false,
 attempt integer NOT NULL DEFAULT 1 CHECK(attempt > 0),
 error_code varchar(64),
 error_summary text,
 started_at timestamptz,
 completed_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id),
 FOREIGN KEY(graph_id,source_document_id) REFERENCES v1_source_document(graph_id,id),
 FOREIGN KEY(change_set_id) REFERENCES v1_graph_change_set(id),
 UNIQUE(owner_user_id,graph_id,client_request_id),
 UNIQUE(owner_user_id,graph_id,content_sha256),
 CHECK(source_document_id=id),
 CONSTRAINT uq_v1_document_owner UNIQUE(id,owner_user_id),
 CONSTRAINT uq_v1_document_graph UNIQUE(graph_id,id)
);
CREATE INDEX idx_v1_document_graph ON v1_document_import(owner_user_id,graph_id,created_at DESC);
CREATE INDEX idx_v1_document_active ON v1_document_import(status,updated_at)
 WHERE status IN ('RECEIVED','PARSING','CHUNKING','EXTRACTING','NORMALIZING','VALIDATING_EVIDENCE');

CREATE TABLE v1_document_chunk (
 id uuid PRIMARY KEY,
 document_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 sequence_no integer NOT NULL CHECK(sequence_no >= 0),
 section_path text NOT NULL DEFAULT '',
 start_offset integer NOT NULL CHECK(start_offset >= 0),
 end_offset integer NOT NULL CHECK(end_offset > start_offset),
 page_start integer CHECK(page_start IS NULL OR page_start > 0),
 page_end integer CHECK(page_end IS NULL OR page_end >= page_start),
 content text NOT NULL CHECK(length(content) > 0),
 context_before text NOT NULL DEFAULT '',
 context_after text NOT NULL DEFAULT '',
 content_sha256 char(64) NOT NULL,
 status varchar(16) NOT NULL DEFAULT 'PENDING'
   CHECK(status IN ('PENDING','EXTRACTING','EXTRACTED','FAILED','CANCELLED')),
 attempt integer NOT NULL DEFAULT 0 CHECK(attempt >= 0),
 extraction_result jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(extraction_result)='object'),
 error_code varchar(64),
 error_summary text,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(document_id,owner_user_id) REFERENCES v1_document_import(id,owner_user_id),
 UNIQUE(document_id,sequence_no),
 CONSTRAINT uq_v1_chunk_document UNIQUE(document_id,id)
);
CREATE INDEX idx_v1_chunk_status ON v1_document_chunk(document_id,status,sequence_no);

CREATE TABLE v1_document_model_call (
 id uuid PRIMARY KEY,
 document_id uuid NOT NULL,
 chunk_id uuid NOT NULL,
 attempt integer NOT NULL CHECK(attempt > 0),
 provider varchar(32) NOT NULL,
 model varchar(128) NOT NULL,
 status varchar(16) NOT NULL CHECK(status IN ('SUCCEEDED','FAILED','TIMED_OUT','CANCELLED')),
 input_tokens bigint NOT NULL DEFAULT 0 CHECK(input_tokens >= 0),
 output_tokens bigint NOT NULL DEFAULT 0 CHECK(output_tokens >= 0),
 total_tokens bigint NOT NULL DEFAULT 0 CHECK(total_tokens >= 0),
 estimated_cost_usd numeric(14,6),
 duration_ms bigint NOT NULL CHECK(duration_ms >= 0),
 error_code varchar(64),
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(document_id,chunk_id) REFERENCES v1_document_chunk(document_id,id),
 UNIQUE(chunk_id,attempt)
);
CREATE INDEX idx_v1_document_call ON v1_document_model_call(document_id,created_at);

-- Add precise document provenance without changing older evidence semantics.
ALTER TABLE v1_evidence ADD COLUMN chunk_id uuid;
ALTER TABLE v1_evidence ADD COLUMN change_operation_id uuid;
ALTER TABLE v1_evidence ADD COLUMN start_offset integer;
ALTER TABLE v1_evidence ADD COLUMN end_offset integer;
ALTER TABLE v1_evidence ADD COLUMN page_number integer;
ALTER TABLE v1_evidence ADD COLUMN section_path text;
ALTER TABLE v1_evidence ADD COLUMN support_type varchar(16)
 CHECK(support_type IS NULL OR support_type IN ('DIRECT','INFERRED','INSUFFICIENT','CONFLICTED'));
ALTER TABLE v1_evidence ADD COLUMN evidence_key char(64);
ALTER TABLE v1_evidence ADD FOREIGN KEY(source_id,chunk_id)
 REFERENCES v1_document_chunk(document_id,id);
ALTER TABLE v1_evidence ADD FOREIGN KEY(change_operation_id) REFERENCES v1_change_operation(id);
ALTER TABLE v1_evidence ADD CHECK(start_offset IS NULL OR start_offset >= 0);
ALTER TABLE v1_evidence ADD CHECK(end_offset IS NULL OR end_offset > start_offset);
CREATE UNIQUE INDEX uq_v1_document_evidence_key ON v1_evidence(evidence_key)
 WHERE evidence_key IS NOT NULL;
CREATE INDEX idx_v1_evidence_chunk ON v1_evidence(source_id,chunk_id);
