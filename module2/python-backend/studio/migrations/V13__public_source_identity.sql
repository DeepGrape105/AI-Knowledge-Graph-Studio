-- An observed public source has one stable identity within a Graph.
-- Existing document sources and historic evidence are left intact.
CREATE UNIQUE INDEX IF NOT EXISTS uq_v1_public_source_graph_ref
 ON v1_source_document(graph_id,source_kind,source_ref)
 WHERE source_kind IN ('WIKIPEDIA','FIXTURE') AND source_ref IS NOT NULL;
