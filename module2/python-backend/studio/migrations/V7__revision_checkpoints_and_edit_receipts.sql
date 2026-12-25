-- Formal graph revisions are captured after the domain mutation and revision bump.
-- These checkpoints are independent of task execution events and of React Flow visibility.
CREATE TABLE v1_revision_checkpoint (
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 domain varchar(12) NOT NULL CHECK (domain IN ('KNOWLEDGE','ANNOTATION','VIEW')),
 revision bigint NOT NULL CHECK (revision >= 0),
 snapshot jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY (graph_id,domain,revision),
 FOREIGN KEY (graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_revision_owner ON v1_revision_checkpoint(owner_user_id,graph_id,domain,revision DESC);

CREATE TABLE v1_edit_receipt (
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 operation_id uuid NOT NULL,
 fingerprint char(64) NOT NULL,
 domain varchar(12) NOT NULL CHECK (domain IN ('KNOWLEDGE','ANNOTATION','VIEW')),
 result_revision bigint NOT NULL DEFAULT -1 CHECK (result_revision >= -1),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(owner_user_id,operation_id),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_edit_receipt_graph ON v1_edit_receipt(graph_id,created_at DESC);

CREATE FUNCTION v1_capture_graph_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP = 'INSERT' OR NEW.knowledge_revision <> OLD.knowledge_revision OR NOT EXISTS
   (SELECT 1 FROM v1_revision_checkpoint WHERE graph_id=NEW.id AND domain='KNOWLEDGE' AND revision=NEW.knowledge_revision) THEN
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
  SELECT NEW.id,NEW.owner_user_id,'KNOWLEDGE',NEW.knowledge_revision,
   jsonb_build_object('concepts',COALESCE((SELECT jsonb_agg(jsonb_build_object(
     'id',c.id,'label',c.label,'definition',c.definition,'disambiguation',c.disambiguation,
     'entityVersion',c.entity_version) ORDER BY c.created_at,c.id)
     FROM v1_concept c WHERE c.graph_id=NEW.id AND c.deleted_at IS NULL),'[]'::jsonb),
    'relations',COALESCE((SELECT jsonb_agg(jsonb_build_object(
     'id',r.id,'sourceConceptId',r.source_concept_id,'targetConceptId',r.target_concept_id,
     'label',r.label,'category',r.category,'entityVersion',r.entity_version) ORDER BY r.created_at,r.id)
     FROM v1_relation r JOIN v1_concept s ON s.graph_id=r.graph_id AND s.id=r.source_concept_id
     JOIN v1_concept t ON t.graph_id=r.graph_id AND t.id=r.target_concept_id
     WHERE r.graph_id=NEW.id AND r.deleted_at IS NULL AND s.deleted_at IS NULL AND t.deleted_at IS NULL),'[]'::jsonb));
 END IF;
 IF TG_OP = 'INSERT' OR NEW.annotation_revision <> OLD.annotation_revision OR NOT EXISTS
   (SELECT 1 FROM v1_revision_checkpoint WHERE graph_id=NEW.id AND domain='ANNOTATION' AND revision=NEW.annotation_revision) THEN
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
  SELECT NEW.id,NEW.owner_user_id,'ANNOTATION',NEW.annotation_revision,
   jsonb_build_object('annotations',COALESCE((SELECT jsonb_agg(jsonb_build_object(
     'conceptId',a.concept_id,'content',a.content,'noteRevision',a.note_revision) ORDER BY a.concept_id)
     FROM v1_annotation a WHERE a.graph_id=NEW.id AND a.deleted_at IS NULL),'[]'::jsonb));
 END IF;
 IF TG_OP = 'INSERT' OR NEW.view_revision <> OLD.view_revision OR NOT EXISTS
   (SELECT 1 FROM v1_revision_checkpoint WHERE graph_id=NEW.id AND domain='VIEW' AND revision=NEW.view_revision) THEN
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
  SELECT NEW.id,NEW.owner_user_id,'VIEW',NEW.view_revision,
   jsonb_build_object('positions',COALESCE((SELECT jsonb_agg(jsonb_build_object(
     'conceptId',p.concept_id,'x',p.x,'y',p.y,'manuallyPositioned',p.manually_positioned)
     ORDER BY p.concept_id) FROM v1_concept_position p
     WHERE p.graph_id=NEW.id AND p.view_id=(SELECT id FROM v1_graph_view WHERE graph_id=NEW.id AND is_default)
     ),'[]'::jsonb));
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_capture_graph_revision AFTER INSERT OR UPDATE OF
 knowledge_revision,annotation_revision,view_revision ON v1_graph
 FOR EACH ROW EXECUTE FUNCTION v1_capture_graph_revision();
-- Existing V1 graphs receive a baseline at their current revision; earlier states cannot be inferred.
UPDATE v1_graph SET knowledge_revision=knowledge_revision,
 annotation_revision=annotation_revision,view_revision=view_revision;
