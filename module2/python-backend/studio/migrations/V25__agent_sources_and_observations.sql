CREATE TABLE studio_attachment (
 message_id uuid PRIMARY KEY REFERENCES studio_chat_message(id),
 filename text NOT NULL,
 media_type text NOT NULL,
 format text NOT NULL CHECK (format IN ('TXT', 'MARKDOWN', 'PDF')),
 sha256 char(64) NOT NULL,
 byte_size integer NOT NULL CHECK (byte_size BETWEEN 1 AND 5242880),
 payload bytea,
 document_id uuid REFERENCES v1_document_import(id),
 CHECK ((payload IS NULL) <> (document_id IS NULL))
);

CREATE TABLE studio_tool_observation (
 id uuid PRIMARY KEY,
 run_id uuid NOT NULL REFERENCES studio_agent_run(id),
 revision integer NOT NULL CHECK (revision > 0),
 generation bigint NOT NULL CHECK (generation > 0),
 tool text NOT NULL CHECK (tool IN ('search_graph', 'graph_neighbors', 'read_document')),
 input jsonb NOT NULL CHECK (jsonb_typeof(input) = 'object'),
 output jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX studio_tool_observation_run_idx ON studio_tool_observation(run_id, generation, created_at);

CREATE TABLE studio_evidence_binding (
 change_set_id uuid NOT NULL REFERENCES studio_change_set(id),
 operation_id uuid NOT NULL,
 evidence_id uuid NOT NULL REFERENCES v1_evidence(id),
 observation_id uuid NOT NULL REFERENCES studio_tool_observation(id),
 PRIMARY KEY (change_set_id, operation_id, evidence_id)
);
