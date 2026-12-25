-- Hardening after V14. V14 remains unchanged because it may already be applied.
-- Current participant rows are not attribute snapshots; forbid semantic rewrites until History is integrated.
CREATE OR REPLACE FUNCTION v1_assertion_participant_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'AssertionParticipant requires soft removal by a future version'; END IF;
 IF OLD IS DISTINCT FROM NEW THEN
  RAISE EXCEPTION 'AssertionParticipant attributes are immutable before History integration';
 END IF;
 RETURN NEW;
END $$;

-- Relation removal is represented only by omission from the next VersionRelation set.
CREATE OR REPLACE FUNCTION v1_participant_relation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'ParticipantRelation cannot be physically deleted'; END IF;
 IF OLD IS DISTINCT FROM NEW THEN
  RAISE EXCEPTION 'ParticipantRelation is immutable; use a new version membership set';
 END IF;
 RETURN NEW;
END $$;

-- V14's live-row indexes would keep an omitted relation unique forever. Enforce
-- symmetric/directed uniqueness on the formal version membership instead.
ALTER TABLE v1_participant_relation ADD CONSTRAINT uq_v15_participant_relation_version_identity
 UNIQUE(graph_id,assertion_id,id,from_participant_id,to_participant_id,predicate);
ALTER TABLE v1_assertion_version_relation ADD COLUMN predicate varchar(24);
ALTER TABLE v1_assertion_version_relation DISABLE TRIGGER trg_v1_version_relation_immutable;
UPDATE v1_assertion_version_relation vr SET predicate=pr.predicate
 FROM v1_participant_relation pr
 WHERE pr.graph_id=vr.graph_id AND pr.assertion_id=vr.assertion_id AND pr.id=vr.relation_id;
ALTER TABLE v1_assertion_version_relation ENABLE TRIGGER trg_v1_version_relation_immutable;
ALTER TABLE v1_assertion_version_relation ALTER COLUMN predicate SET NOT NULL;
ALTER TABLE v1_assertion_version_relation ADD CONSTRAINT ck_v15_version_relation_predicate
 CHECK(predicate IN ('COMPLEMENTS','PRECEDES'));
ALTER TABLE v1_assertion_version_relation ADD CONSTRAINT fk_v15_version_relation_identity
 FOREIGN KEY(graph_id,assertion_id,relation_id,from_participant_id,to_participant_id,predicate)
 REFERENCES v1_participant_relation(graph_id,assertion_id,id,from_participant_id,to_participant_id,predicate);
CREATE UNIQUE INDEX uq_v15_complements_per_version ON v1_assertion_version_relation
 (graph_id,assertion_id,entity_version,
  LEAST(from_participant_id,to_participant_id),GREATEST(from_participant_id,to_participant_id))
 WHERE predicate='COMPLEMENTS';
CREATE UNIQUE INDEX uq_v15_precedes_per_version ON v1_assertion_version_relation
 (graph_id,assertion_id,entity_version,from_participant_id,to_participant_id)
 WHERE predicate='PRECEDES';
DROP INDEX uq_v1_complements_live_pair;
DROP INDEX uq_v1_precedes_live_direction;

-- An operation is the common serialization boundary for Binding and review log writes.
CREATE FUNCTION v1_assertion_binding_lock_operation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM 1 FROM v1_change_operation
 WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id AND id=NEW.operation_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Binding operation is missing or in another Graph'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v15_binding_lock_operation BEFORE INSERT ON v1_assertion_evidence_binding
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_binding_lock_operation();

CREATE OR REPLACE FUNCTION v1_review_after_binding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE op uuid; change_set uuid;
BEGIN
 IF TG_OP='DELETE' THEN op:=OLD.operation_id; change_set:=OLD.change_set_id;
 ELSE op:=NEW.operation_id; change_set:=NEW.change_set_id; END IF;
 IF op IS NULL THEN
  IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
 END IF;
 PERFORM 1 FROM v1_change_operation WHERE change_set_id=change_set AND id=op FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Review operation is missing'; END IF;
 IF EXISTS(SELECT 1 FROM v1_assertion_evidence_binding
           WHERE change_set_id=change_set AND operation_id=op) THEN
  RAISE EXCEPTION 'Cannot change review after an applied Assertion Binding';
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END $$;
CREATE TRIGGER trg_v15_review_update_lock BEFORE UPDATE OR DELETE ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_review_after_binding_guard();

-- A deferred check closes the READ COMMITTED race when a review INSERT began
-- before a concurrent Binding committed and was waiting for its Operation lock.
CREATE FUNCTION v1_assertion_review_commit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE op uuid; change_set uuid;
BEGIN
 IF TG_OP='DELETE' THEN op:=OLD.operation_id; change_set:=OLD.change_set_id;
 ELSE op:=NEW.operation_id; change_set:=NEW.change_set_id; END IF;
 IF op IS NOT NULL AND EXISTS(SELECT 1 FROM v1_assertion_evidence_binding
                            WHERE change_set_id=change_set AND operation_id=op) THEN
  RAISE EXCEPTION 'Review changed after an applied Assertion Binding';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v15_review_commit_guard
 AFTER INSERT OR UPDATE OR DELETE ON v1_change_review_log
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION v1_assertion_review_commit_guard();

-- The existing Apply tables contain no entity_kind column on AuditItem.
-- Check the actual operation vocabulary, applied identity, audit item and receipt.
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
