-- A review of a candidate is valid only for the exact candidate and dependency closure.
-- Historic applied operations and their review logs are left untouched. Unapplied legacy
-- approvals cannot be proven, so they must be approved again after this migration.
ALTER TABLE v1_change_operation ADD COLUMN candidate_revision bigint NOT NULL DEFAULT 1
 CHECK (candidate_revision > 0);
ALTER TABLE v1_change_review_log ADD COLUMN candidate_revision bigint;
ALTER TABLE v1_change_review_log ADD COLUMN candidate_hash char(64);
ALTER TABLE v1_change_review_log ADD COLUMN candidate_hash_version smallint;
ALTER TABLE v1_change_review_log ADD CONSTRAINT ck_v17_review_snapshot_complete CHECK (
 (candidate_revision IS NULL AND candidate_hash IS NULL AND candidate_hash_version IS NULL)
 OR (candidate_revision > 0 AND candidate_hash ~ '^[0-9a-f]{64}$' AND candidate_hash_version = 1));

-- Invalidation is set-local and transitive. A candidate revision is not a Graph Knowledge Revision.
CREATE FUNCTION v1_candidate_invalidate_closure(p_set uuid, p_operation uuid, p_include_root boolean)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS (
  WITH RECURSIVE affected(id) AS (
   SELECT p_operation
   UNION
   SELECT d.operation_id FROM v1_change_operation_dependency d JOIN affected a
    ON d.change_set_id=p_set AND d.depends_on_operation_id=a.id
  )
  SELECT 1 FROM v1_change_operation o JOIN affected a ON a.id=o.id
   WHERE o.change_set_id=p_set AND o.status='APPLIED'
     AND (p_include_root OR o.id<>p_operation)
 ) THEN RAISE EXCEPTION 'Cannot change an applied candidate dependency'; END IF;
 WITH RECURSIVE affected(id) AS (
  SELECT p_operation
  UNION
  SELECT d.operation_id FROM v1_change_operation_dependency d JOIN affected a
   ON d.change_set_id=p_set AND d.depends_on_operation_id=a.id
 )
 UPDATE v1_change_operation o SET candidate_revision=candidate_revision+1,
  review_decision='PENDING',status='PENDING',conflict_reason=NULL,updated_at=now()
 FROM affected a WHERE o.change_set_id=p_set AND o.id=a.id
  AND (p_include_root OR o.id<>p_operation);
END $$;

CREATE FUNCTION v1_candidate_semantic_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF ROW(OLD.ordinal,OLD.operation_type,OLD.target_entity_id,OLD.temp_entity_id,OLD.label,
        OLD.definition,OLD.disambiguation,OLD.source_ref_id,OLD.target_ref_id,
        OLD.relation_label,OLD.relation_category,OLD.base_entity_version,OLD.proposed_fields)
    IS DISTINCT FROM
    ROW(NEW.ordinal,NEW.operation_type,NEW.target_entity_id,NEW.temp_entity_id,NEW.label,
        NEW.definition,NEW.disambiguation,NEW.source_ref_id,NEW.target_ref_id,
        NEW.relation_label,NEW.relation_category,NEW.base_entity_version,NEW.proposed_fields) THEN
  IF OLD.status='APPLIED' THEN RAISE EXCEPTION 'Applied candidate is immutable'; END IF;
  NEW.candidate_revision:=OLD.candidate_revision+1;
  NEW.review_decision:='PENDING';
  NEW.status:='PENDING';
  NEW.conflict_reason:=NULL;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v17_candidate_semantic_update BEFORE UPDATE ON v1_change_operation
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_semantic_update();

CREATE FUNCTION v1_candidate_semantic_dependents() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF ROW(OLD.ordinal,OLD.operation_type,OLD.target_entity_id,OLD.temp_entity_id,OLD.label,
        OLD.definition,OLD.disambiguation,OLD.source_ref_id,OLD.target_ref_id,
        OLD.relation_label,OLD.relation_category,OLD.base_entity_version,OLD.proposed_fields)
    IS DISTINCT FROM
    ROW(NEW.ordinal,NEW.operation_type,NEW.target_entity_id,NEW.temp_entity_id,NEW.label,
        NEW.definition,NEW.disambiguation,NEW.source_ref_id,NEW.target_ref_id,
        NEW.relation_label,NEW.relation_category,NEW.base_entity_version,NEW.proposed_fields) THEN
  PERFORM v1_candidate_invalidate_closure(NEW.change_set_id,NEW.id,false);
 END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER trg_v17_candidate_semantic_dependents AFTER UPDATE ON v1_change_operation
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_semantic_dependents();

CREATE FUNCTION v1_candidate_dependency_changed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p_set uuid; p_operation uuid;
BEGIN
 IF TG_OP='UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN RETURN NULL; END IF;
 p_set:=CASE WHEN TG_OP='DELETE' THEN OLD.change_set_id ELSE NEW.change_set_id END;
 p_operation:=CASE WHEN TG_OP='DELETE' THEN OLD.operation_id ELSE NEW.operation_id END;
 PERFORM v1_candidate_invalidate_closure(p_set,p_operation,true);
 IF TG_OP='UPDATE' THEN
  IF (OLD.change_set_id,OLD.operation_id) IS DISTINCT FROM
     (NEW.change_set_id,NEW.operation_id) THEN
   PERFORM v1_candidate_invalidate_closure(OLD.change_set_id,OLD.operation_id,true);
  END IF;
 END IF;
 RETURN NULL;
END $$;
CREATE TRIGGER trg_v17_operation_dependency_changed
 AFTER INSERT OR UPDATE OR DELETE ON v1_change_operation_dependency
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_dependency_changed();
CREATE TRIGGER trg_v17_entity_dependency_changed
 AFTER INSERT OR UPDATE OR DELETE ON v1_change_entity_dependency
 FOR EACH ROW EXECUTE FUNCTION v1_candidate_dependency_changed();

-- A newly recorded approval snapshot is append-only. Older V2-V16 logs keep their
-- original representation and are not retroactively given an invented hash.
CREATE FUNCTION v1_review_snapshot_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.candidate_hash IS NOT NULL THEN
  RAISE EXCEPTION 'Reviewed candidate snapshot is immutable';
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v17_review_snapshot_immutable BEFORE UPDATE OR DELETE ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_review_snapshot_immutable();

-- Preserve historic decisions, invalidate only unapplied approvals of unknown content.
CREATE TEMP TABLE v17_invalidated_approvals ON COMMIT DROP AS
 SELECT id,change_set_id FROM v1_change_operation
 WHERE status<>'APPLIED' AND review_decision='APPROVED';
UPDATE v1_change_operation o SET review_decision='PENDING',status='PENDING',
 conflict_reason='Approval predates candidate snapshot',updated_at=now()
FROM v17_invalidated_approvals i WHERE o.id=i.id;
INSERT INTO v1_change_review_log(id,change_set_id,operation_id,actor_user_id,
 decision,decision_source,rationale,structured_result)
SELECT gen_random_uuid(),i.change_set_id,i.id,s.owner_user_id,
 'APPROVAL_INVALIDATED','DETERMINISTIC','Approval predates candidate snapshot',
 '{"reason":"LEGACY_APPROVAL_WITHOUT_SNAPSHOT"}'::jsonb
FROM v17_invalidated_approvals i JOIN v1_graph_change_set s ON s.id=i.change_set_id;
UPDATE v1_graph_change_set s SET status=CASE WHEN EXISTS(
 SELECT 1 FROM v1_change_operation o WHERE o.change_set_id=s.id AND o.status='APPLIED'
) THEN 'PARTIALLY_APPLIED' ELSE 'IN_REVIEW' END,updated_at=now()
WHERE EXISTS(SELECT 1 FROM v17_invalidated_approvals i WHERE i.change_set_id=s.id);

-- A later semantic suggestion does not supersede the last material human decision.
-- EDITED and migration invalidation remain material events, never approvals.
CREATE OR REPLACE FUNCTION v1_binding_review_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE latest_id uuid; latest_decision text; latest_source text; reviewer uuid;
        op_type text; op_review text; op_status text; op_entity uuid;
        item_type text; item_entity uuid;
        applied_owner uuid; applied_revision bigint; receipt_revision bigint; receipt_status text;
        version_revision bigint;
BEGIN
 SELECT id,decision,decision_source,actor_user_id
 INTO latest_id,latest_decision,latest_source,reviewer
 FROM v1_change_review_log
 WHERE change_set_id=NEW.change_set_id AND operation_id=NEW.operation_id
   AND (decision_source='USER' OR decision IN ('APPROVAL_INVALIDATED','SUPERSEDED'))
 ORDER BY review_order DESC LIMIT 1;
 SELECT operation_type,review_decision,status,applied_entity_id
 INTO op_type,op_review,op_status,op_entity FROM v1_change_operation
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
  OR op_review IS DISTINCT FROM 'APPROVED' OR op_status IS DISTINCT FROM 'APPLIED'
  OR op_type NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION')
  OR op_type IS DISTINCT FROM item_type OR op_entity IS DISTINCT FROM NEW.assertion_id
  OR item_entity IS DISTINCT FROM NEW.assertion_id OR receipt_status IS DISTINCT FROM 'APPLIED'
  OR version_revision IS DISTINCT FROM applied_revision
  OR receipt_revision IS DISTINCT FROM applied_revision THEN
  RAISE EXCEPTION 'Binding lacks a consistent final Assertion approval and Apply audit';
 END IF;
 RETURN NULL;
END $$;
