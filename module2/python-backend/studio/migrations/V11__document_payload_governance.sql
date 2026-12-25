-- Retain document identity, source metadata and task audit after payload purge.
-- Existing rows remain unchanged; retention is opt-in through configuration.
ALTER TABLE v1_document_import ALTER COLUMN raw_content DROP NOT NULL;
ALTER TABLE v1_document_import ADD COLUMN payload_purged_at timestamptz;
ALTER TABLE v1_document_import ADD COLUMN purge_attempts integer NOT NULL DEFAULT 0 CHECK(purge_attempts>=0);
ALTER TABLE v1_document_import ADD COLUMN purge_error varchar(160);
ALTER TABLE v1_document_import ADD COLUMN cleanup_checked_at timestamptz;
CREATE INDEX idx_v1_document_retention ON v1_document_import(created_at,id)
 WHERE payload_purged_at IS NULL AND status IN ('CANDIDATES_READY','FAILED','CANCELLED','TIMED_OUT');
CREATE TABLE v1_document_purge_audit (
 id bigserial PRIMARY KEY,
 document_id uuid NOT NULL REFERENCES v1_document_import(id),
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 outcome varchar(20) NOT NULL CHECK(outcome IN ('PURGED','DEFERRED','FAILED')),
 reason varchar(160) NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_document_purge_audit_owner ON v1_document_purge_audit(owner_user_id,graph_id,created_at DESC);
