-- V18 is additive to V14-V17. No historic review or Binding is backfilled.
ALTER TABLE v1_change_review_log ADD COLUMN candidate_snapshot jsonb;
ALTER TABLE v1_change_review_log ADD COLUMN hash_algorithm varchar(16);
ALTER TABLE v1_change_review_log ADD COLUMN canonicalization_version smallint;
ALTER TABLE v1_change_review_log DROP CONSTRAINT ck_v17_review_snapshot_complete;
ALTER TABLE v1_change_review_log ADD CONSTRAINT ck_v18_review_snapshot_contract CHECK ((
 (candidate_revision IS NULL AND candidate_hash IS NULL AND candidate_hash_version IS NULL
  AND candidate_snapshot IS NULL AND hash_algorithm IS NULL AND canonicalization_version IS NULL)
 OR (candidate_revision IS NOT NULL AND candidate_revision > 0
  AND candidate_hash IS NOT NULL AND candidate_hash ~ '^[0-9a-f]{64}$' AND candidate_hash_version=1
  AND candidate_snapshot IS NULL AND hash_algorithm IS NULL AND canonicalization_version IS NULL)
 OR (candidate_revision IS NOT NULL AND candidate_revision > 0
  AND candidate_hash IS NOT NULL AND candidate_hash ~ '^[0-9a-f]{64}$' AND candidate_hash_version=2
  AND candidate_snapshot IS NOT NULL AND jsonb_typeof(candidate_snapshot)='object'
  AND hash_algorithm='SHA-256'
  AND canonicalization_version=2)) IS TRUE);

-- The existing source_context contains Agent source summaries and document review context.
-- Keep the whole context in the review projection; never duplicate SourceDocument raw content.
CREATE FUNCTION v1_candidate_planned_concept_v2(p_set uuid,p_ref uuid) RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE found_count integer; planned uuid;
BEGIN
 IF p_ref IS NULL THEN RETURN NULL; END IF;
 SELECT count(*),min(CASE WHEN operation_type='BIND_CONCEPT' THEN target_entity_id
                          ELSE temp_entity_id END)
 INTO found_count,planned FROM v1_change_operation
 WHERE change_set_id=p_set AND temp_entity_id=p_ref
  AND operation_type IN ('CREATE_CONCEPT','BIND_CONCEPT');
 IF found_count>1 OR (found_count=1 AND planned IS NULL) THEN
  RAISE EXCEPTION 'Ambiguous candidate Concept identity'; END IF;
 RETURN coalesce(planned,p_ref);
END $$;

-- This is a database-owned, versioned CONTENT projection. candidateRevision is a separate
-- field; V2 Java will hash the semantic projection with a pinned canonicalization algorithm.
CREATE FUNCTION v1_candidate_projection_v2(p_set uuid,p_operation uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE AS $$
DECLARE root_op v1_change_operation%ROWTYPE; set_row v1_graph_change_set%ROWTYPE;
        op v1_change_operation%ROWTYPE; cycle_found boolean; operation_rows jsonb:='[]'::jsonb;
        operation_deps jsonb; entity_deps jsonb; kind text; planned uuid;
BEGIN
 SELECT * INTO set_row FROM v1_graph_change_set WHERE id=p_set;
 SELECT * INTO root_op FROM v1_change_operation WHERE change_set_id=p_set AND id=p_operation;
 IF set_row.id IS NULL OR root_op.id IS NULL OR root_op.graph_id IS DISTINCT FROM set_row.graph_id THEN
  RAISE EXCEPTION 'Candidate projection target is missing or in another Graph'; END IF;
 WITH RECURSIVE closure(id,path,cyclic) AS (
  SELECT p_operation,ARRAY[p_operation],false
  UNION ALL
  SELECT d.depends_on_operation_id,c.path||d.depends_on_operation_id,
   d.depends_on_operation_id=ANY(c.path)
  FROM closure c JOIN v1_change_operation_dependency d
   ON d.change_set_id=p_set AND d.operation_id=c.id WHERE NOT c.cyclic
 ) SELECT coalesce(bool_or(cyclic),false) INTO cycle_found FROM closure;
 IF cycle_found THEN RAISE EXCEPTION 'Candidate dependency cycle'; END IF;
 FOR op IN
  WITH RECURSIVE closure(id) AS (
   SELECT p_operation UNION SELECT d.depends_on_operation_id
   FROM closure c JOIN v1_change_operation_dependency d
    ON d.change_set_id=p_set AND d.operation_id=c.id
  ) SELECT o.* FROM v1_change_operation o WHERE o.change_set_id=p_set
    AND o.id IN (SELECT id FROM closure) ORDER BY o.id
 LOOP
  kind:=CASE WHEN op.operation_type LIKE '%CONCEPT%' THEN 'CONCEPT'
             WHEN op.operation_type LIKE '%RELATION%' THEN 'RELATION'
             WHEN op.operation_type LIKE '%ASSERTION%' THEN 'ASSERTION' END;
  IF kind IS NULL THEN RAISE EXCEPTION 'Unsupported candidate operation type'; END IF;
  planned:=CASE WHEN op.operation_type IN ('CREATE_CONCEPT','CREATE_RELATION','CREATE_ASSERTION')
    THEN op.temp_entity_id WHEN op.operation_type='BIND_CONCEPT' THEN op.target_entity_id
    ELSE op.target_entity_id END;
  SELECT coalesce(jsonb_agg(to_jsonb(depends_on_operation_id) ORDER BY depends_on_operation_id),'[]'::jsonb)
   INTO operation_deps FROM v1_change_operation_dependency
   WHERE change_set_id=p_set AND operation_id=op.id;
  SELECT coalesce(jsonb_agg(jsonb_build_object('kind',entity_kind,'entityId',entity_id,
    'expectedEntityVersion',expected_entity_version,'readFields',read_fields,
    'baseSnapshot',base_snapshot) ORDER BY entity_kind,entity_id),'[]'::jsonb)
   INTO entity_deps FROM v1_change_entity_dependency
   WHERE change_set_id=p_set AND operation_id=op.id;
  operation_rows:=operation_rows||jsonb_build_array(jsonb_build_object(
   'id',op.id,'ordinal',op.ordinal,'candidateRevision',op.candidate_revision,
   'operationType',op.operation_type,'entityKind',kind,
   'targetEntityId',op.target_entity_id,'tempEntityId',op.temp_entity_id,
   'label',op.label,'definition',op.definition,'disambiguation',op.disambiguation,
   'sourceRefId',op.source_ref_id,'targetRefId',op.target_ref_id,
   'relationLabel',op.relation_label,'relationCategory',op.relation_category,
   'baseEntityVersion',op.base_entity_version,'proposedFields',op.proposed_fields,
   'operationDependencies',operation_deps,'entityDependencies',entity_deps,
   'identityPlan',jsonb_build_object('entityId',planned,
     'sourceConceptId',CASE WHEN kind='RELATION' THEN
        v1_candidate_planned_concept_v2(p_set,op.source_ref_id) END,
     'targetConceptId',CASE WHEN kind='RELATION' THEN
        v1_candidate_planned_concept_v2(p_set,op.target_ref_id) END)));
 END LOOP;
 RETURN jsonb_build_object('schemaVersion',2,'graphId',set_row.graph_id,
  'changeSetId',p_set,'operationId',p_operation,
  'candidateRevision',root_op.candidate_revision,
  'sourceType',set_row.source_type,'sourceRef',set_row.source_ref,
  'sourceContext',set_row.source_context,'operations',operation_rows);
END $$;

-- Source identity and review context are fixed at creation. A correction requires a new ChangeSet.
CREATE FUNCTION v1_candidate_source_immutable_v18() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (OLD.graph_id,OLD.owner_user_id,OLD.source_type,OLD.source_ref,OLD.source_context)
    IS DISTINCT FROM
    (NEW.graph_id,NEW.owner_user_id,NEW.source_type,NEW.source_ref,NEW.source_context) THEN
  RAISE EXCEPTION 'ChangeSet source identity and context are immutable'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v18_candidate_source_immutable BEFORE UPDATE ON v1_graph_change_set
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_source_immutable_v18();

-- Applied identity must equal the deterministic plan and cannot be rewritten later.
CREATE FUNCTION v1_candidate_applied_identity_v18() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE planned uuid;
BEGIN
 IF TG_OP='UPDATE' THEN
  IF OLD.status='APPLIED' AND
    (NEW.status IS DISTINCT FROM OLD.status OR NEW.applied_entity_id IS DISTINCT FROM OLD.applied_entity_id) THEN
   RAISE EXCEPTION 'Applied candidate identity is immutable'; END IF;
 END IF;
 IF NEW.status='APPLIED' THEN
  planned:=CASE WHEN NEW.operation_type IN ('CREATE_CONCEPT','CREATE_RELATION','CREATE_ASSERTION')
   THEN NEW.temp_entity_id WHEN NEW.operation_type='BIND_CONCEPT' THEN NEW.target_entity_id
   ELSE NEW.target_entity_id END;
  IF planned IS NULL OR NEW.applied_entity_id IS DISTINCT FROM planned THEN
   RAISE EXCEPTION 'Applied candidate identity differs from approved plan'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v18_candidate_applied_identity BEFORE INSERT OR UPDATE ON v1_change_operation
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_applied_identity_v18();

-- The V14 default allocated order before V15's BEFORE INSERT Operation lock.
ALTER TABLE v1_change_review_log ALTER COLUMN review_order DROP DEFAULT;
CREATE FUNCTION v1_review_insert_v18() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_revision bigint; review_owner uuid; review_graph uuid;
BEGIN
 IF NEW.review_order IS NOT NULL THEN RAISE EXCEPTION 'Caller cannot assign review_order'; END IF;
 SELECT graph_id,owner_user_id INTO review_graph,review_owner FROM v1_graph_change_set
  WHERE id=NEW.change_set_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'Review ChangeSet is missing'; END IF;
 PERFORM 1 FROM v1_graph WHERE id=review_graph FOR KEY SHARE;
 PERFORM 1 FROM v1_graph_change_set WHERE id=NEW.change_set_id FOR KEY SHARE;
 IF NEW.decision_source='USER' AND EXISTS(
   SELECT 1 FROM v1_change_review_log WHERE change_set_id=NEW.change_set_id
    AND operation_id IS NULL AND decision='SUPERSEDED'
 ) THEN RAISE EXCEPTION 'Superseded ChangeSet cannot receive a new user review'; END IF;
 IF NEW.operation_id IS NOT NULL THEN
  SELECT candidate_revision INTO current_revision FROM v1_change_operation
   WHERE change_set_id=NEW.change_set_id AND id=NEW.operation_id FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'Review operation is missing'; END IF;
 END IF;
 NEW.review_order:=nextval('v1_change_review_order_seq');
 IF NEW.candidate_hash_version=2 THEN
  IF NEW.operation_id IS NULL OR NEW.decision_source<>'USER'
     OR NEW.decision NOT IN ('APPROVED','REJECTED','PENDING')
     OR NEW.actor_user_id IS DISTINCT FROM review_owner
     OR NEW.candidate_revision IS DISTINCT FROM current_revision
     OR NEW.candidate_snapshot IS DISTINCT FROM
        v1_candidate_projection_v2(NEW.change_set_id,NEW.operation_id) THEN
   RAISE EXCEPTION 'V2 review snapshot does not match the current candidate'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v18_review_insert BEFORE INSERT ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_review_insert_v18();

-- Match the Graph -> ChangeSet -> Operation lock order for Binding. KEY SHARE
-- permits independent reviews within a ChangeSet to proceed concurrently.
CREATE OR REPLACE FUNCTION v1_assertion_binding_lock_operation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM 1 FROM v1_graph WHERE id=NEW.graph_id FOR KEY SHARE;
 PERFORM 1 FROM v1_graph_change_set WHERE graph_id=NEW.graph_id AND id=NEW.change_set_id FOR KEY SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Binding ChangeSet is missing or in another Graph'; END IF;
 PERFORM 1 FROM v1_change_operation
 WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id AND id=NEW.operation_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Binding operation is missing or in another Graph'; END IF;
 RETURN NEW;
END $$;

-- Existing records are preserved and become append-only from V18 onward.
CREATE OR REPLACE FUNCTION v1_review_snapshot_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'ReviewLog is append-only'; END $$;

-- A new Binding must have a V2 review; the existing deferred trigger applies this
-- replacement only to new INSERTs, so existing historic Bindings remain untouched.
CREATE OR REPLACE FUNCTION v1_binding_review_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE latest_id uuid; latest_decision text; latest_source text; reviewer uuid;
        review_revision bigint; review_hash text; review_version smallint;
        review_algorithm text; review_canon smallint; review_snapshot jsonb;
        op_type text; op_review text; op_status text; op_entity uuid; op_revision bigint;
        item_type text; item_entity uuid;
        applied_owner uuid; applied_revision bigint; receipt_revision bigint; receipt_status text;
        version_revision bigint;
BEGIN
 SELECT id,decision,decision_source,actor_user_id,candidate_revision,candidate_hash,
  candidate_hash_version,hash_algorithm,canonicalization_version,candidate_snapshot
 INTO latest_id,latest_decision,latest_source,reviewer,review_revision,review_hash,
  review_version,review_algorithm,review_canon,review_snapshot
 FROM v1_change_review_log WHERE change_set_id=NEW.change_set_id AND operation_id=NEW.operation_id
  AND (decision_source='USER' OR decision IN ('APPROVAL_INVALIDATED','SUPERSEDED'))
 ORDER BY review_order DESC LIMIT 1;
 SELECT operation_type,review_decision,status,applied_entity_id,candidate_revision
 INTO op_type,op_review,op_status,op_entity,op_revision FROM v1_change_operation
 WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id AND id=NEW.operation_id;
 SELECT operation_type,entity_id INTO item_type,item_entity FROM v1_change_audit_item
 WHERE audit_batch_id=NEW.audit_batch_id AND operation_id=NEW.operation_id AND id=NEW.audit_item_id;
 SELECT b.owner_user_id,b.knowledge_revision_after,r.result_revision,r.status
 INTO applied_owner,applied_revision,receipt_revision,receipt_status
 FROM v1_change_audit_batch b JOIN v1_change_apply_request r
 ON r.owner_user_id=b.owner_user_id AND r.request_id=b.apply_request_id
 AND r.graph_id=b.graph_id AND r.change_set_id=b.change_set_id
 WHERE b.graph_id=NEW.graph_id AND b.change_set_id=NEW.change_set_id AND b.id=NEW.audit_batch_id;
 SELECT knowledge_revision INTO version_revision FROM v1_assertion_version
 WHERE graph_id=NEW.graph_id AND assertion_id=NEW.assertion_id AND entity_version=NEW.entity_version;
 IF latest_id IS DISTINCT FROM NEW.review_log_id OR latest_decision IS DISTINCT FROM 'APPROVED'
  OR latest_source IS DISTINCT FROM 'USER' OR reviewer IS DISTINCT FROM applied_owner
  OR review_version IS DISTINCT FROM 2 OR review_algorithm IS DISTINCT FROM 'SHA-256'
  OR review_canon IS DISTINCT FROM 2 OR review_hash IS NULL OR review_snapshot IS NULL
  OR review_revision IS DISTINCT FROM op_revision
  OR review_snapshot IS DISTINCT FROM v1_candidate_projection_v2(NEW.change_set_id,NEW.operation_id)
  OR op_review IS DISTINCT FROM 'APPROVED' OR op_status IS DISTINCT FROM 'APPLIED'
  OR op_type NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION')
  OR op_type IS DISTINCT FROM item_type OR op_entity IS DISTINCT FROM NEW.assertion_id
  OR item_entity IS DISTINCT FROM NEW.assertion_id OR receipt_status IS DISTINCT FROM 'APPLIED'
  OR version_revision IS DISTINCT FROM applied_revision
  OR receipt_revision IS DISTINCT FROM applied_revision THEN
  RAISE EXCEPTION 'Binding lacks a matching V2 Assertion review and Apply audit';
 END IF;
 RETURN NULL;
END $$;

-- Historic V17 approvals lack an observed V2 payload. Require a fresh human decision.
-- Keep this data change after all ReviewLog DDL: its deferred audit triggers remain
-- pending until transaction commit and PostgreSQL will not ALTER the table afterwards.
CREATE TEMP TABLE v18_invalidated_approvals ON COMMIT DROP AS
 SELECT id,change_set_id FROM v1_change_operation
 WHERE status<>'APPLIED' AND review_decision='APPROVED';
UPDATE v1_change_operation o SET review_decision='PENDING',status='PENDING',
 conflict_reason='Approval predates V2 candidate snapshot',updated_at=now()
FROM v18_invalidated_approvals i WHERE o.id=i.id;
INSERT INTO v1_change_review_log(id,change_set_id,operation_id,actor_user_id,
 decision,decision_source,rationale,structured_result)
SELECT gen_random_uuid(),i.change_set_id,i.id,s.owner_user_id,
 'APPROVAL_INVALIDATED','DETERMINISTIC','Approval predates V2 candidate snapshot',
 '{"reason":"PRE_V2_APPROVAL_WITHOUT_OBSERVED_PAYLOAD"}'::jsonb
FROM v18_invalidated_approvals i JOIN v1_graph_change_set s ON s.id=i.change_set_id;
UPDATE v1_graph_change_set s SET status=CASE WHEN EXISTS(
 SELECT 1 FROM v1_change_operation o WHERE o.change_set_id=s.id AND o.status='APPLIED'
) THEN 'PARTIALLY_APPLIED' ELSE 'IN_REVIEW' END,updated_at=now()
WHERE EXISTS(SELECT 1 FROM v18_invalidated_approvals i WHERE i.change_set_id=s.id);
