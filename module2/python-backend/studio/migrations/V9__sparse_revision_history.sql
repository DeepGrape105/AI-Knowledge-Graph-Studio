-- V7 checkpoints remain immutable history sources. New revisions use a structured
-- delta chain with a bounded replay distance; no old checkpoint is deleted.
CREATE TABLE v1_revision_journal (
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 domain varchar(12) NOT NULL CHECK(domain IN ('KNOWLEDGE','ANNOTATION','VIEW')),
 revision bigint NOT NULL CHECK(revision > 0),
 patch jsonb NOT NULL CHECK(jsonb_typeof(patch)='object'),
 source_kind varchar(24) NOT NULL DEFAULT 'MANUAL'
  CHECK(source_kind IN ('MANUAL','CHANGESET','HISTORY_RESTORE')),
 operation_id uuid,
 change_set_id uuid REFERENCES v1_graph_change_set(id),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(graph_id,domain,revision),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_revision_journal_owner
 ON v1_revision_journal(owner_user_id,graph_id,domain,revision DESC);

CREATE TABLE v1_revision_head (
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 domain varchar(12) NOT NULL CHECK(domain IN ('KNOWLEDGE','ANNOTATION','VIEW')),
 revision bigint NOT NULL CHECK(revision >= 0),
 snapshot jsonb NOT NULL,
 PRIMARY KEY(graph_id,domain),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);

CREATE FUNCTION v1_history_state(p_graph uuid,p_domain text) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE result jsonb; concepts jsonb; relations jsonb; evidence jsonb; annotations jsonb; positions jsonb;
BEGIN
 IF p_domain='KNOWLEDGE' THEN
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'id',c.id,'label',c.label,'definition',c.definition,'disambiguation',c.disambiguation,
    'entityVersion',c.entity_version) ORDER BY c.created_at,c.id)
    ,'[]'::jsonb) INTO concepts FROM v1_concept c
    WHERE c.graph_id=p_graph AND c.deleted_at IS NULL;
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'id',r.id,'sourceConceptId',r.source_concept_id,'targetConceptId',r.target_concept_id,
    'label',r.label,'category',r.category,'entityVersion',r.entity_version) ORDER BY r.created_at,r.id)
    ,'[]'::jsonb) INTO relations FROM v1_relation r
    JOIN v1_concept s ON s.graph_id=r.graph_id AND s.id=r.source_concept_id
    JOIN v1_concept t ON t.graph_id=r.graph_id AND t.id=r.target_concept_id
    WHERE r.graph_id=p_graph AND r.deleted_at IS NULL AND s.deleted_at IS NULL
      AND t.deleted_at IS NULL;
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
    'id',e.id,'sourceId',e.source_id,'conceptId',e.concept_id,'relationId',e.relation_id,
    'locator',e.locator,'excerpt',e.excerpt,'verificationStatus',e.verification_status,
    'chunkId',e.chunk_id,'changeOperationId',e.change_operation_id,
    'startOffset',e.start_offset,'endOffset',e.end_offset,'pageNumber',e.page_number,
    'sectionPath',e.section_path,'supportType',e.support_type,'evidenceKey',e.evidence_key)
    ORDER BY e.id),'[]'::jsonb) INTO evidence FROM v1_evidence e
    WHERE e.graph_id=p_graph AND
      ((e.concept_id IS NOT NULL AND EXISTS(SELECT 1 FROM v1_concept c
        WHERE c.graph_id=p_graph AND c.id=e.concept_id AND c.deleted_at IS NULL))
       OR (e.relation_id IS NOT NULL AND EXISTS(SELECT 1 FROM v1_relation r
        JOIN v1_concept s ON s.graph_id=r.graph_id AND s.id=r.source_concept_id
        JOIN v1_concept t ON t.graph_id=r.graph_id AND t.id=r.target_concept_id
        WHERE r.graph_id=p_graph AND r.id=e.relation_id AND r.deleted_at IS NULL
          AND s.deleted_at IS NULL AND t.deleted_at IS NULL)));
  result:=jsonb_build_object('concepts',concepts,'relations',relations,'evidence',evidence);
 ELSIF p_domain='ANNOTATION' THEN
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
   'conceptId',a.concept_id,'content',a.content,'noteRevision',a.note_revision)
   ORDER BY a.concept_id),'[]'::jsonb) INTO annotations FROM v1_annotation a
   WHERE a.graph_id=p_graph AND a.deleted_at IS NULL;
  result:=jsonb_build_object('annotations',annotations);
 ELSIF p_domain='VIEW' THEN
  SELECT COALESCE(jsonb_agg(jsonb_build_object(
   'conceptId',p.concept_id,'x',p.x,'y',p.y,'manuallyPositioned',p.manually_positioned)
   ORDER BY p.concept_id),'[]'::jsonb) INTO positions FROM v1_concept_position p
   WHERE p.graph_id=p_graph AND p.view_id=(SELECT id FROM v1_graph_view
     WHERE graph_id=p_graph AND is_default);
  result:=jsonb_build_object('positions',positions);
 ELSE RAISE EXCEPTION 'Unknown history domain %',p_domain;
 END IF;
 RETURN result;
END $$;

CREATE FUNCTION v1_history_diff(p_before jsonb,p_after jsonb,p_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE fields text[]; field_name text; key_name text; upserts jsonb; removes jsonb;
 prior_rows jsonb; result jsonb:='{}';
BEGIN
 fields:=CASE p_domain WHEN 'KNOWLEDGE' THEN ARRAY['concepts','relations','evidence']
  WHEN 'ANNOTATION' THEN ARRAY['annotations'] WHEN 'VIEW' THEN ARRAY['positions']
  ELSE NULL END;
 IF fields IS NULL THEN RAISE EXCEPTION 'Unknown history domain %',p_domain; END IF;
 FOREACH field_name IN ARRAY fields LOOP
  key_name:=CASE WHEN field_name IN ('annotations','positions') THEN 'conceptId' ELSE 'id' END;
  SELECT COALESCE(jsonb_agg(n.value),'[]'::jsonb) INTO upserts
   FROM jsonb_array_elements(COALESCE(p_after->field_name,'[]'::jsonb)) n
   WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(p_before->field_name,'[]'::jsonb)) o
    WHERE o.value->>key_name=n.value->>key_name AND o.value=n.value);
  SELECT COALESCE(jsonb_agg(o.value->>key_name),'[]'::jsonb) INTO removes
   FROM jsonb_array_elements(COALESCE(p_before->field_name,'[]'::jsonb)) o
   WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(p_after->field_name,'[]'::jsonb)) n
    WHERE n.value->>key_name=o.value->>key_name);
  SELECT COALESCE(jsonb_agg(o.value),'[]'::jsonb) INTO prior_rows
   FROM jsonb_array_elements(COALESCE(p_before->field_name,'[]'::jsonb)) o
   WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(COALESCE(p_after->field_name,'[]'::jsonb)) n
    WHERE n.value->>key_name=o.value->>key_name AND n.value=o.value);
  result:=result||jsonb_build_object(field_name,
   jsonb_build_object('before',prior_rows,'upserts',upserts,'removes',removes));
 END LOOP;
 RETURN result;
END $$;

-- A full current state is kept once per graph/domain. The delta is committed in
-- the same transaction as the domain mutation and its revision bump.
CREATE FUNCTION v1_record_revision(p_graph uuid,p_owner uuid,p_domain text,p_old bigint,p_new bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE before_state jsonb; after_state jsonb; head_revision bigint;
BEGIN
 IF p_new<>p_old+1 THEN RAISE EXCEPTION 'Non-contiguous % revision: % -> %',p_domain,p_old,p_new; END IF;
 SELECT revision,snapshot INTO head_revision,before_state FROM v1_revision_head
  WHERE graph_id=p_graph AND domain=p_domain FOR UPDATE;
 IF NOT FOUND OR head_revision<>p_old THEN
  RAISE EXCEPTION 'History head mismatch for graph % domain %',p_graph,p_domain;
 END IF;
 after_state:=v1_history_state(p_graph,p_domain);
 INSERT INTO v1_revision_journal(graph_id,owner_user_id,domain,revision,patch)
  VALUES(p_graph,p_owner,p_domain,p_new,v1_history_diff(before_state,after_state,p_domain));
 UPDATE v1_revision_head SET revision=p_new,snapshot=after_state
  WHERE graph_id=p_graph AND domain=p_domain;
 -- S/M measurements: complete Knowledge snapshots average 5.7/36.1 KB,
 -- while one edit usually changes one entity. At most 63 deltas are replayed.
 IF p_new%64=0 THEN
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
   VALUES(p_graph,p_owner,p_domain,p_new,after_state);
 END IF;
END $$;

-- Seed heads from the authoritative current tables, and enrich only the last
-- existing Knowledge checkpoint with its current Evidence associations.
INSERT INTO v1_revision_head(graph_id,owner_user_id,domain,revision,snapshot)
SELECT g.id,g.owner_user_id,d.domain,
 CASE d.domain WHEN 'KNOWLEDGE' THEN g.knowledge_revision
  WHEN 'ANNOTATION' THEN g.annotation_revision ELSE g.view_revision END,
 v1_history_state(g.id,d.domain)
FROM v1_graph g CROSS JOIN (VALUES('KNOWLEDGE'),('ANNOTATION'),('VIEW')) d(domain);
UPDATE v1_revision_checkpoint c SET snapshot=h.snapshot
FROM v1_revision_head h WHERE c.graph_id=h.graph_id AND c.domain=h.domain
 AND c.revision=h.revision AND c.domain='KNOWLEDGE';

DROP TRIGGER trg_v1_capture_graph_revision ON v1_graph;
CREATE FUNCTION v1_capture_sparse_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  INSERT INTO v1_revision_head(graph_id,owner_user_id,domain,revision,snapshot)
  SELECT NEW.id,NEW.owner_user_id,d.domain,0,v1_history_state(NEW.id,d.domain)
  FROM (VALUES('KNOWLEDGE'),('ANNOTATION'),('VIEW')) d(domain);
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
  SELECT graph_id,owner_user_id,domain,revision,snapshot FROM v1_revision_head WHERE graph_id=NEW.id;
 ELSE
  IF NEW.knowledge_revision<>OLD.knowledge_revision THEN
   PERFORM v1_record_revision(NEW.id,NEW.owner_user_id,'KNOWLEDGE',OLD.knowledge_revision,NEW.knowledge_revision);
  END IF;
  IF NEW.annotation_revision<>OLD.annotation_revision THEN
   PERFORM v1_record_revision(NEW.id,NEW.owner_user_id,'ANNOTATION',OLD.annotation_revision,NEW.annotation_revision);
  END IF;
  IF NEW.view_revision<>OLD.view_revision THEN
   PERFORM v1_record_revision(NEW.id,NEW.owner_user_id,'VIEW',OLD.view_revision,NEW.view_revision);
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_capture_sparse_revision AFTER INSERT OR UPDATE OF
 knowledge_revision,annotation_revision,view_revision ON v1_graph
 FOR EACH ROW EXECUTE FUNCTION v1_capture_sparse_revision();
