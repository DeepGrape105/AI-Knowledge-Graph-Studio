CREATE TABLE studio_chunk_extraction (
 task_id uuid NOT NULL,
 revision integer NOT NULL,
 document_id uuid NOT NULL,
 chunk_id uuid NOT NULL,
 pipeline_hash char(64) NOT NULL,
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
 result jsonb CHECK (result IS NULL OR jsonb_typeof(result)='object'),
 error_code text,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(task_id,revision,chunk_id),
 FOREIGN KEY(task_id,revision) REFERENCES studio_task_revision(task_id,number),
 FOREIGN KEY(document_id,chunk_id) REFERENCES v1_document_chunk(document_id,id) ON DELETE CASCADE,
 CHECK(result IS NULL OR error_code IS NULL)
);

ALTER TABLE studio_attachment ADD COLUMN purged_at timestamptz;
ALTER TABLE studio_attachment ADD COLUMN created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE studio_attachment DROP CONSTRAINT studio_attachment_check;
ALTER TABLE studio_attachment ADD CHECK (
 (purged_at IS NULL AND ((payload IS NULL) <> (document_id IS NULL)))
 OR (purged_at IS NOT NULL AND payload IS NULL AND document_id IS NULL)
);
CREATE INDEX studio_attachment_document_idx ON studio_attachment(document_id) WHERE document_id IS NOT NULL;
ALTER TABLE studio_agent_run ADD COLUMN available_at timestamptz NOT NULL DEFAULT now();
CREATE INDEX studio_run_available_idx ON studio_agent_run(available_at,id) WHERE status IN ('QUEUED','RUNNING');
