-- Keep deduplication for live payloads while allowing reimport after a
-- retention purge. Old rows and audit remain available by their stable IDs.
ALTER TABLE v1_document_import
 DROP CONSTRAINT v1_document_import_owner_user_id_graph_id_content_sha256_key;
CREATE UNIQUE INDEX uq_v1_document_live_content
 ON v1_document_import(owner_user_id,graph_id,content_sha256)
 WHERE payload_purged_at IS NULL;
