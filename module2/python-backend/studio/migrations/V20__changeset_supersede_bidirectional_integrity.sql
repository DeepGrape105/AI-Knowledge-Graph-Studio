-- V20 closes the gap where a caller could force V19's deferred Binding check
-- before appending a set-level SUPERSEDED event in the same transaction.
-- Previously committed Bindings of partially applied ChangeSets remain valid.

-- The existing V15 Binding trigger invokes this function before taking its
-- Operation lock. Serialize both writers on the ChangeSet row in the order
-- Graph -> ChangeSet -> Operation. FOR UPDATE conflicts with another writer's
-- FOR UPDATE; FOR KEY SHARE does not provide this serialization boundary.
CREATE OR REPLACE FUNCTION v1_assertion_binding_lock_operation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM 1 FROM v1_graph WHERE id=NEW.graph_id FOR KEY SHARE;
 PERFORM 1 FROM v1_graph_change_set
 WHERE graph_id=NEW.graph_id AND id=NEW.change_set_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Binding ChangeSet is missing or in another Graph'; END IF;
 IF EXISTS (SELECT 1 FROM v1_change_review_log
            WHERE change_set_id=NEW.change_set_id AND operation_id IS NULL
              AND decision='SUPERSEDED') THEN
  RAISE EXCEPTION 'Superseded ChangeSet cannot create a new Assertion Binding';
 END IF;
 PERFORM 1 FROM v1_change_operation
 WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id AND id=NEW.operation_id FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION 'Binding operation is missing or in another Graph'; END IF;
 RETURN NEW;
END $$;

-- This is the reverse, non-deferrable guard. PostgreSQL exposes the inserting
-- transaction of an append-only Binding via xmin. A visible row whose inserting
-- transaction is still in progress belongs to this transaction (including a
-- live savepoint); an already committed historical Binding is allowed. This
-- check cannot be disabled by SET CONSTRAINTS. The V19 deferred check remains.
CREATE FUNCTION v1_review_insert_v20() RETURNS trigger LANGUAGE plpgsql AS $$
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
   RAISE EXCEPTION 'Invalid ChangeSet supersede event';
  END IF;
  PERFORM 1 FROM v1_graph_change_set WHERE id=NEW.change_set_id FOR UPDATE;
  IF EXISTS (SELECT 1 FROM v1_assertion_evidence_binding b
             WHERE b.change_set_id=NEW.change_set_id
               AND pg_xact_status((b.xmin::text)::xid8)='in progress') THEN
   RAISE EXCEPTION 'Cannot supersede a ChangeSet with a new Binding in the same transaction';
  END IF;
  -- V19's Operation constraint is deferrable too. Do not let a caller check it
  -- early, then record SUPERSEDED after reactivating an unfinished Operation.
  -- An APPLIED row from a prior committed transaction remains historic.
  IF EXISTS (SELECT 1 FROM v1_change_operation o
             WHERE o.change_set_id=NEW.change_set_id AND NOT (
               (o.status='REJECTED' AND o.review_decision='REJECTED'
                AND o.applied_entity_id IS NULL)
               OR (o.status='APPLIED' AND o.review_decision='APPROVED'
                   AND o.applied_entity_id IS NOT NULL
                   AND pg_xact_status((o.xmin::text)::xid8)='committed'))) THEN
   RAISE EXCEPTION 'Cannot supersede a ChangeSet with unfinished or newly applied operations';
  END IF;
  IF EXISTS (SELECT 1 FROM v1_change_review_log
             WHERE change_set_id=NEW.change_set_id AND operation_id IS NULL
               AND decision='SUPERSEDED') THEN
   RAISE EXCEPTION 'ChangeSet was already superseded';
  END IF;
 ELSE
  PERFORM 1 FROM v1_graph_change_set WHERE id=NEW.change_set_id FOR KEY SHARE;
 END IF;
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

DROP TRIGGER trg_v18_review_insert ON v1_change_review_log;
CREATE TRIGGER trg_v18_review_insert BEFORE INSERT ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_review_insert_v20();
