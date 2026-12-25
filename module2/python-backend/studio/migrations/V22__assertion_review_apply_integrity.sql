-- Assertion V2 approvals use the complete V21 projection. Existing reviews are immutable.
-- V15 already replaced relation uniqueness with uq_v15_*_per_version.
-- Participant identity is immutable, so its role/order is unique among members
-- of one Version, including when a replacement ID reuses a former display order.
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM v1_assertion_version_participant m
   JOIN v1_assertion_participant p ON p.graph_id=m.graph_id
     AND p.assertion_id=m.assertion_id AND p.id=m.participant_id
   GROUP BY m.graph_id,m.assertion_id,m.entity_version,p.role,p.display_order HAVING count(*)>1) THEN
  RAISE EXCEPTION 'Historic Assertion version has duplicate role/order'; END IF;
END $$;
CREATE FUNCTION v1_assertion_version_role_order_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE same_order integer;
BEGIN
 SELECT count(*) INTO same_order FROM v1_assertion_version_participant m
 JOIN v1_assertion_participant p ON p.graph_id=m.graph_id
   AND p.assertion_id=m.assertion_id AND p.id=m.participant_id
 WHERE m.graph_id=NEW.graph_id AND m.assertion_id=NEW.assertion_id
   AND m.entity_version=NEW.entity_version
   AND (p.role,p.display_order)=(SELECT role,display_order FROM v1_assertion_participant
      WHERE graph_id=NEW.graph_id AND assertion_id=NEW.assertion_id AND id=NEW.participant_id);
 IF same_order>1 THEN RAISE EXCEPTION 'Duplicate Assertion version participant role/order'; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v22_assertion_version_role_order
 AFTER INSERT ON v1_assertion_version_participant DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_version_role_order_guard();
DROP INDEX uq_v1_participant_live_order;

CREATE FUNCTION v1_candidate_projection_for_review_v22(p_set uuid,p_operation uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE kind text; payload jsonb; projection jsonb; item jsonb;
BEGIN
 SELECT operation_type,proposed_fields INTO kind,payload FROM v1_change_operation
  WHERE change_set_id=p_set AND id=p_operation;
 IF NOT FOUND THEN RAISE EXCEPTION 'Review operation is missing'; END IF;
 IF kind NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION') THEN
  RETURN v1_candidate_projection_v2(p_set,p_operation);
 END IF;
 IF jsonb_typeof(payload)<>'object' OR payload->>'payloadVersion'<>'1' THEN
  RAISE EXCEPTION 'Invalid Assertion candidate payload'; END IF;
 IF kind='DELETE_ASSERTION' THEN
  IF payload->'deleted' IS DISTINCT FROM 'true'::jsonb
     OR payload->>'targetAssertionId' IS NULL
     OR payload->>'expectedEntityVersion' IS NULL
     OR EXISTS(SELECT 1 FROM jsonb_object_keys(payload) AS key
       WHERE key NOT IN ('payloadVersion','targetAssertionId','expectedEntityVersion','deleted')) THEN
   RAISE EXCEPTION 'Invalid Assertion tombstone'; END IF;
 ELSE
  IF payload->'deleted' IS DISTINCT FROM 'false'::jsonb
     OR payload->>'factType' IS NULL
     OR jsonb_typeof(payload->'participants') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'relations') IS DISTINCT FROM 'array'
     OR jsonb_typeof(payload->'evidenceBindings') IS DISTINCT FROM 'array'
     OR (kind='CREATE_ASSERTION' AND payload->>'tempAssertionId' IS NULL)
     OR (kind='UPDATE_ASSERTION' AND (payload->>'targetAssertionId' IS NULL
         OR payload->>'expectedEntityVersion' IS NULL)) THEN
   RAISE EXCEPTION 'Incomplete Assertion candidate payload'; END IF;
  IF EXISTS(SELECT 1 FROM jsonb_array_elements(payload->'participants') AS p
    WHERE jsonb_typeof(p)<>'object') OR EXISTS(
    SELECT 1 FROM jsonb_array_elements(payload->'relations') AS r
    WHERE jsonb_typeof(r)<>'object') OR EXISTS(
    SELECT 1 FROM jsonb_array_elements(payload->'evidenceBindings') AS e
    WHERE jsonb_typeof(e)<>'object') THEN
   RAISE EXCEPTION 'Invalid Assertion candidate member'; END IF;
 END IF;
 projection:=v1_candidate_projection_assertion_v21(p_set,p_operation);
 FOR item IN SELECT value FROM jsonb_array_elements(projection #> '{assertionContext,participants}') LOOP
  IF item->>'kind'='EXISTING_CONCEPT' AND
     (item->'conceptFact' IS NULL OR item #> '{conceptFact,deleted}'='true'::jsonb) THEN
   RAISE EXCEPTION 'Assertion Concept is not active'; END IF;
 END LOOP;
 FOR item IN SELECT value FROM jsonb_array_elements(projection #> '{assertionContext,evidence}') LOOP
  IF item #> '{evidenceFact,exists}' IS DISTINCT FROM 'true'::jsonb
     OR item->>'evidenceScope' IS DISTINCT FROM item #>> '{evidenceFact,evidenceScope}' THEN
   RAISE EXCEPTION 'Assertion Evidence or Source is unavailable'; END IF;
 END LOOP;
 RETURN projection;
END $$;

-- Called before formal writes. The row is a proof, never another knowledge source.
CREATE TABLE v1_assertion_apply_proof (
 graph_id uuid NOT NULL, change_set_id uuid NOT NULL, operation_id uuid NOT NULL,
 owner_user_id uuid NOT NULL, request_id uuid NOT NULL, review_log_id uuid NOT NULL,
 candidate_revision bigint NOT NULL CHECK(candidate_revision>0), candidate_snapshot jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(graph_id,change_set_id,operation_id),
 FOREIGN KEY(graph_id,change_set_id,operation_id)
  REFERENCES v1_change_operation(graph_id,change_set_id,id),
 FOREIGN KEY(change_set_id,operation_id,review_log_id)
  REFERENCES v1_change_review_log(change_set_id,operation_id,id),
 FOREIGN KEY(owner_user_id,request_id,graph_id,change_set_id)
  REFERENCES v1_change_apply_request(owner_user_id,request_id,graph_id,change_set_id)
  DEFERRABLE INITIALLY DEFERRED);
CREATE INDEX idx_v1_assertion_proof_request ON v1_assertion_apply_proof(owner_user_id,request_id);

CREATE FUNCTION v1_assertion_apply_proof_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE op v1_change_operation%ROWTYPE; last_review v1_change_review_log%ROWTYPE;
        graph_owner uuid; projection jsonb; item jsonb; target uuid;
BEGIN
 PERFORM 1 FROM v1_graph WHERE id=NEW.graph_id FOR KEY SHARE;
 SELECT owner_user_id INTO graph_owner FROM v1_graph_change_set
  WHERE graph_id=NEW.graph_id AND id=NEW.change_set_id FOR UPDATE;
 IF NOT FOUND OR graph_owner IS DISTINCT FROM NEW.owner_user_id THEN
  RAISE EXCEPTION 'Assertion Apply proof Graph or owner mismatch'; END IF;
 SELECT * INTO op FROM v1_change_operation WHERE graph_id=NEW.graph_id
  AND change_set_id=NEW.change_set_id AND id=NEW.operation_id FOR UPDATE;
 IF NOT FOUND OR op.operation_type NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION')
    OR op.status<>'APPROVED' OR op.review_decision<>'APPROVED' THEN
  RAISE EXCEPTION 'Assertion Apply proof requires an approved operation'; END IF;
 IF EXISTS(SELECT 1 FROM v1_change_review_log WHERE change_set_id=NEW.change_set_id
      AND operation_id IS NULL AND decision='SUPERSEDED') THEN
  RAISE EXCEPTION 'Superseded ChangeSet cannot create an Apply proof'; END IF;
 SELECT * INTO last_review FROM v1_change_review_log
  WHERE change_set_id=NEW.change_set_id AND operation_id=NEW.operation_id
    AND (decision_source='USER' OR decision IN ('APPROVAL_INVALIDATED','SUPERSEDED'))
  ORDER BY review_order DESC LIMIT 1;
 IF last_review.id IS DISTINCT FROM NEW.review_log_id
    OR last_review.decision IS DISTINCT FROM 'APPROVED'
    OR last_review.decision_source IS DISTINCT FROM 'USER'
    OR last_review.actor_user_id IS DISTINCT FROM NEW.owner_user_id
    OR last_review.candidate_hash_version IS DISTINCT FROM 2
    OR last_review.hash_algorithm IS DISTINCT FROM 'SHA-256'
    OR last_review.canonicalization_version IS DISTINCT FROM 2
    OR last_review.candidate_revision IS DISTINCT FROM op.candidate_revision
    OR NEW.candidate_revision IS DISTINCT FROM op.candidate_revision THEN
  RAISE EXCEPTION 'Assertion Apply proof lacks current V2 USER approval'; END IF;
 -- Lock all facts used by V21 in stable table/UUID order. An UPDATE after an RR
 -- snapshot causes PostgreSQL serialization failure instead of a stale proof.
 IF op.target_entity_id IS NOT NULL THEN
  PERFORM 1 FROM v1_canonical_assertion WHERE graph_id=NEW.graph_id
    AND id=op.target_entity_id FOR SHARE;
 END IF;
 FOR target IN SELECT DISTINCT (p #>> '{conceptRef,conceptId}')::uuid
   FROM jsonb_array_elements(coalesce(op.proposed_fields->'participants','[]'::jsonb)) p
   WHERE p #>> '{conceptRef,kind}'='EXISTING_CONCEPT' ORDER BY 1 LOOP
  PERFORM 1 FROM v1_concept WHERE graph_id=NEW.graph_id AND id=target FOR SHARE;
 END LOOP;
 FOR target IN SELECT DISTINCT (e->>'evidenceId')::uuid
   FROM jsonb_array_elements(coalesce(op.proposed_fields->'evidenceBindings','[]'::jsonb)) e
   ORDER BY 1 LOOP
  PERFORM 1 FROM v1_evidence WHERE graph_id=NEW.graph_id AND id=target FOR SHARE;
 END LOOP;
 FOR target IN SELECT DISTINCT e.source_id FROM v1_evidence e
   JOIN jsonb_array_elements(coalesce(op.proposed_fields->'evidenceBindings','[]'::jsonb)) x
     ON e.id=(x->>'evidenceId')::uuid
   WHERE e.graph_id=NEW.graph_id ORDER BY 1 LOOP
  PERFORM 1 FROM v1_source_document WHERE graph_id=NEW.graph_id AND id=target FOR SHARE;
  PERFORM 1 FROM v1_document_import WHERE graph_id=NEW.graph_id AND id=target FOR SHARE;
 END LOOP;
 projection:=v1_candidate_projection_for_review_v22(NEW.change_set_id,NEW.operation_id);
 IF projection IS DISTINCT FROM last_review.candidate_snapshot
    OR NEW.candidate_snapshot IS DISTINCT FROM projection THEN
  RAISE EXCEPTION 'Assertion Apply proof differs from approved candidate'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v22_assertion_apply_proof BEFORE INSERT ON v1_assertion_apply_proof
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_apply_proof_guard();
CREATE TRIGGER trg_v22_assertion_apply_proof_immutable BEFORE UPDATE OR DELETE
 ON v1_assertion_apply_proof FOR EACH ROW EXECUTE FUNCTION v1_assertion_append_only();

-- Preserve V20's supersede and lock behavior; only the V2 projection is dispatched.
CREATE OR REPLACE FUNCTION v1_review_insert_v20() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_revision bigint; review_owner uuid; review_graph uuid;
BEGIN
 IF NEW.review_order IS NOT NULL THEN RAISE EXCEPTION 'Caller cannot assign review_order'; END IF;
 SELECT graph_id,owner_user_id INTO review_graph,review_owner FROM v1_graph_change_set
  WHERE id=NEW.change_set_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'Review ChangeSet is missing'; END IF;
 PERFORM 1 FROM v1_graph WHERE id=review_graph FOR KEY SHARE;
 IF NEW.decision='SUPERSEDED' THEN
  IF NEW.operation_id IS NOT NULL OR NEW.decision_source IS DISTINCT FROM 'DETERMINISTIC'
     OR NEW.actor_user_id IS DISTINCT FROM review_owner THEN
   RAISE EXCEPTION 'Invalid ChangeSet supersede event'; END IF;
  PERFORM 1 FROM v1_graph_change_set WHERE id=NEW.change_set_id FOR UPDATE;
  IF EXISTS (SELECT 1 FROM v1_assertion_evidence_binding b
             WHERE b.change_set_id=NEW.change_set_id
               AND pg_xact_status((b.xmin::text)::xid8)='in progress') THEN
   RAISE EXCEPTION 'Cannot supersede a ChangeSet with a new Binding in the same transaction'; END IF;
  IF EXISTS (SELECT 1 FROM v1_change_operation o WHERE o.change_set_id=NEW.change_set_id
     AND NOT ((o.status='REJECTED' AND o.review_decision='REJECTED' AND o.applied_entity_id IS NULL)
      OR (o.status='APPLIED' AND o.review_decision='APPROVED' AND o.applied_entity_id IS NOT NULL
          AND pg_xact_status((o.xmin::text)::xid8)='committed'))) THEN
   RAISE EXCEPTION 'Cannot supersede a ChangeSet with unfinished or newly applied operations'; END IF;
  IF EXISTS (SELECT 1 FROM v1_change_review_log WHERE change_set_id=NEW.change_set_id
      AND operation_id IS NULL AND decision='SUPERSEDED') THEN
   RAISE EXCEPTION 'ChangeSet was already superseded'; END IF;
 ELSE
  PERFORM 1 FROM v1_graph_change_set WHERE id=NEW.change_set_id FOR KEY SHARE;
 END IF;
 IF NEW.decision_source='USER' AND EXISTS(SELECT 1 FROM v1_change_review_log
    WHERE change_set_id=NEW.change_set_id AND operation_id IS NULL AND decision='SUPERSEDED') THEN
  RAISE EXCEPTION 'Superseded ChangeSet cannot receive a new user review'; END IF;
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
        v1_candidate_projection_for_review_v22(NEW.change_set_id,NEW.operation_id) THEN
   RAISE EXCEPTION 'V2 review snapshot does not match the current candidate'; END IF;
 END IF;
 RETURN NEW;
END $$;

-- V18's deferred guard must inspect the pre-Apply projection, not a root
-- already changed by an UPDATE_ASSERTION in this transaction.
CREATE OR REPLACE FUNCTION v1_binding_review_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE latest_id uuid; latest_decision text; latest_source text; reviewer uuid;
 review_revision bigint; review_hash text; review_version smallint;
 review_algorithm text; review_canon smallint; review_snapshot jsonb;
 op_type text; op_review text; op_status text; op_entity uuid; op_revision bigint;
 item_type text; item_entity uuid; applied_owner uuid; applied_revision bigint;
 receipt_revision bigint; receipt_status text; version_revision bigint;
 proof_snapshot jsonb; selected jsonb; apply_request uuid;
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
 SELECT b.owner_user_id,b.knowledge_revision_after,r.result_revision,r.status,b.apply_request_id
 INTO applied_owner,applied_revision,receipt_revision,receipt_status,apply_request
 FROM v1_change_audit_batch b JOIN v1_change_apply_request r
 ON r.owner_user_id=b.owner_user_id AND r.request_id=b.apply_request_id
 AND r.graph_id=b.graph_id AND r.change_set_id=b.change_set_id
 WHERE b.graph_id=NEW.graph_id AND b.change_set_id=NEW.change_set_id AND b.id=NEW.audit_batch_id;
 SELECT knowledge_revision INTO version_revision FROM v1_assertion_version
 WHERE graph_id=NEW.graph_id AND assertion_id=NEW.assertion_id AND entity_version=NEW.entity_version;
 SELECT candidate_snapshot INTO proof_snapshot FROM v1_assertion_apply_proof
 WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id
 AND operation_id=NEW.operation_id AND owner_user_id=applied_owner
 AND request_id=apply_request AND review_log_id=NEW.review_log_id;
 IF latest_id IS DISTINCT FROM NEW.review_log_id OR latest_decision IS DISTINCT FROM 'APPROVED'
  OR latest_source IS DISTINCT FROM 'USER' OR reviewer IS DISTINCT FROM applied_owner
  OR review_version IS DISTINCT FROM 2 OR review_algorithm IS DISTINCT FROM 'SHA-256'
  OR review_canon IS DISTINCT FROM 2 OR review_hash IS NULL OR review_snapshot IS NULL
  OR review_revision IS DISTINCT FROM op_revision OR proof_snapshot IS NULL
  OR proof_snapshot IS DISTINCT FROM review_snapshot
  OR op_review IS DISTINCT FROM 'APPROVED' OR op_status IS DISTINCT FROM 'APPLIED'
  OR op_type NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION')
  OR op_type IS DISTINCT FROM item_type OR op_entity IS DISTINCT FROM NEW.assertion_id
  OR item_entity IS DISTINCT FROM NEW.assertion_id OR receipt_status IS DISTINCT FROM 'APPLIED'
  OR version_revision IS DISTINCT FROM applied_revision
  OR receipt_revision IS DISTINCT FROM applied_revision THEN
  RAISE EXCEPTION 'Binding lacks a matching V2 Assertion review and Apply audit'; END IF;
 -- The root operation need not be first in the UUID-sorted transitive closure.
 SELECT x.value INTO selected FROM jsonb_array_elements(proof_snapshot->'operations') o,
   LATERAL jsonb_array_elements(coalesce(o.value #> '{proposedFields,evidenceBindings}','[]'::jsonb)) x
  WHERE o.value->>'id'=NEW.operation_id::text
   AND x.value->>'evidenceId'=NEW.evidence_id::text
   AND x.value->>'evidenceScope'=NEW.evidence_scope
   AND x.value->>'relationType'=NEW.relation_type
   AND nullif(x.value->>'participantRelationId','') IS NOT DISTINCT FROM
      NEW.participant_relation_id::text LIMIT 1;
 IF selected IS NULL THEN RAISE EXCEPTION 'Binding is absent from the approved Assertion candidate'; END IF;
 RETURN NULL;
END $$;
