-- Portable storage on stock PostgreSQL; vector operators are optional at runtime.
DO $$
BEGIN
 IF EXISTS (SELECT FROM pg_available_extensions WHERE name='vector') THEN
   BEGIN
     CREATE EXTENSION IF NOT EXISTS vector;
   EXCEPTION WHEN insufficient_privilege THEN
     RAISE NOTICE 'Vector extension unavailable to migration role; retaining lexical retrieval';
   END;
 END IF;
END $$;

-- Per-task grant pinned to a particular source, never an implicit graph-wide grant.
CREATE TABLE studio_document_grant (
 task_id uuid NOT NULL REFERENCES studio_agent_task(id) ON DELETE CASCADE,
 document_id uuid NOT NULL REFERENCES v1_document_import(id) ON DELETE CASCADE,
 owner_user_id uuid NOT NULL, document_sha256 char(64) NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(task_id, document_id)
);

CREATE TABLE studio_semantic_index (
 graph_id uuid NOT NULL REFERENCES v1_graph(id) ON DELETE CASCADE,
 kind text NOT NULL, object_id uuid NOT NULL, version text NOT NULL, digest text NOT NULL,
 model text NOT NULL, state text NOT NULL CHECK(state IN ('pending','working','ready','failed')),
 lease uuid, retry_at timestamptz, embedding real[], updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(graph_id,kind,object_id,model),
 CHECK ((state='ready')=(embedding IS NOT NULL)),
 CHECK (embedding IS NULL OR cardinality(embedding)=512)
);
CREATE INDEX studio_semantic_work ON studio_semantic_index(model,state,retry_at) WHERE state<>'ready';

-- Same projection for backfill, completion fencing and retrieval. No raw text copied to the queue.
CREATE VIEW studio_search_source AS
SELECT x.*,encode(sha256(convert_to(x.body,'UTF8')),'hex') AS digest FROM (
 SELECT graph_id,'concept' AS kind,id AS object_id,entity_version::text AS version,
        concat_ws('。',label,definition,disambiguation) AS body,NULL::uuid AS document_id
 FROM v1_concept WHERE deleted_at IS NULL
 UNION ALL
 SELECT graph_id,'assertion',id,entity_version::text,description,NULL
 FROM v1_canonical_assertion WHERE deleted_at IS NULL
 UNION ALL
 SELECT e.graph_id,'evidence',e.id,coalesce(d.content_sha256::text,e.id::text),e.excerpt,NULL
 FROM v1_evidence e LEFT JOIN v1_document_import d ON d.id=e.source_id AND d.graph_id=e.graph_id
 WHERE d.payload_purged_at IS NULL AND e.excerpt<>'' AND (
 EXISTS(SELECT FROM v1_concept c WHERE c.graph_id=e.graph_id AND c.id=e.concept_id AND c.deleted_at IS NULL)
 OR EXISTS(SELECT FROM v1_relation r JOIN v1_concept s ON s.id=r.source_concept_id AND s.deleted_at IS NULL
     JOIN v1_concept t ON t.id=r.target_concept_id AND t.deleted_at IS NULL
     WHERE r.graph_id=e.graph_id AND r.id=e.relation_id AND r.deleted_at IS NULL)
 OR EXISTS(SELECT FROM v1_assertion_evidence_binding b JOIN v1_canonical_assertion a
     ON (a.graph_id,a.id,a.entity_version)=(b.graph_id,b.assertion_id,b.entity_version)
     WHERE b.graph_id=e.graph_id AND b.evidence_id=e.id AND a.deleted_at IS NULL))
 UNION ALL
 SELECT d.graph_id,'chunk',c.id,d.content_sha256::text,c.content,d.id
 FROM v1_document_chunk c JOIN v1_document_import d ON d.id=c.document_id AND c.owner_user_id=d.owner_user_id
 WHERE d.payload_purged_at IS NULL AND d.status='CANDIDATES_READY' AND c.status='EXTRACTED'
 AND c.content_sha256=encode(sha256(convert_to(c.content,'UTF8')),'hex')
 AND (EXISTS(SELECT FROM studio_attachment a WHERE a.document_id=d.id AND a.purged_at IS NULL)
      OR EXISTS(SELECT FROM studio_document_grant g WHERE g.document_id=d.id AND g.owner_user_id=d.owner_user_id
                AND g.document_sha256=d.content_sha256))
) x JOIN v1_graph g ON g.id=x.graph_id WHERE g.deleted_at IS NULL AND x.body<>'';
