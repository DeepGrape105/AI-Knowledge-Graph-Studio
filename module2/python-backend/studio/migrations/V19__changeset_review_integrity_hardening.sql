-- V19 strengthens V18 without rewriting existing reviews, Bindings or applied operations.

-- A supersede event is set-wide (operation_id IS NULL). Check it at commit so a
-- Binding inserted earlier in the same transaction cannot escape the barrier.
CREATE FUNCTION v1_binding_supersede_guard_v19() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF EXISTS (SELECT 1 FROM v1_change_review_log
            WHERE change_set_id=NEW.change_set_id AND operation_id IS NULL
              AND decision='SUPERSEDED') THEN
  RAISE EXCEPTION 'Superseded ChangeSet cannot create a new Assertion Binding';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v19_binding_supersede_guard
 AFTER INSERT ON v1_assertion_evidence_binding
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
 EXECUTE FUNCTION v1_binding_supersede_guard_v19();

-- Supersede first rejects every unfinished operation, then appends the set-level
-- event. The deferred check permits that downgrade in the same transaction, but
-- rejects subsequent reactivation, including a concurrent event committed after
-- the UPDATE statement began. It does not reinterpret older applied rows.
CREATE FUNCTION v1_operation_supersede_guard_v19() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='UPDATE' AND
    (NEW.status,NEW.review_decision,NEW.applied_entity_id) IS NOT DISTINCT FROM
    (OLD.status,OLD.review_decision,OLD.applied_entity_id) THEN
  RETURN NULL;
 END IF;
 IF EXISTS (SELECT 1 FROM v1_change_review_log
            WHERE change_set_id=NEW.change_set_id AND operation_id IS NULL
              AND decision='SUPERSEDED')
    AND (NEW.status IS DISTINCT FROM 'REJECTED'
         OR NEW.review_decision IS DISTINCT FROM 'REJECTED'
         OR NEW.applied_entity_id IS NOT NULL) THEN
  -- An already applied row remains historic, but its identity/status is frozen
  -- by V18 and its decision must not be rewritten after supersede.
  RAISE EXCEPTION 'Superseded ChangeSet operation cannot be reactivated';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v19_operation_supersede_guard
 AFTER INSERT OR UPDATE ON v1_change_operation
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
 EXECUTE FUNCTION v1_operation_supersede_guard_v19();

-- Resolve a Relation endpoint in exactly the same dependency context that the
-- V2 review payload contains. Applied producers are stable under V17/V18 and may
-- be referenced without an outstanding dependency; pending producers may not.
CREATE FUNCTION v1_candidate_endpoint_identity_v19(p_set uuid,p_relation uuid,p_ref uuid)
RETURNS uuid LANGUAGE plpgsql STABLE AS $$
DECLARE producer_id uuid; producer_status text; producer_target uuid;
        producer_type text; producer_count integer; included boolean;
BEGIN
 IF p_ref IS NULL THEN RETURN NULL; END IF;
 SELECT count(*),(array_agg(id ORDER BY id))[1] INTO producer_count,producer_id
 FROM v1_change_operation WHERE change_set_id=p_set AND temp_entity_id=p_ref
  AND operation_type IN ('CREATE_CONCEPT','BIND_CONCEPT');
 IF producer_count>1 THEN RAISE EXCEPTION 'Ambiguous candidate Concept identity'; END IF;
 IF producer_count=0 THEN RETURN p_ref; END IF;
 SELECT status,operation_type,target_entity_id
 INTO producer_status,producer_type,producer_target
 FROM v1_change_operation WHERE id=producer_id;
 IF producer_status IS DISTINCT FROM 'APPLIED' THEN
  WITH RECURSIVE dependencies(id) AS (
   SELECT depends_on_operation_id FROM v1_change_operation_dependency
    WHERE change_set_id=p_set AND operation_id=p_relation
   UNION
   SELECT d.depends_on_operation_id
   FROM dependencies c JOIN v1_change_operation_dependency d
    ON d.change_set_id=p_set AND d.operation_id=c.id
  ) SELECT EXISTS(SELECT 1 FROM dependencies WHERE id=producer_id) INTO included;
  IF NOT included THEN
   RAISE EXCEPTION 'Relation endpoint producer is outside candidate dependency closure';
  END IF;
 END IF;
 IF producer_type='BIND_CONCEPT' THEN
  IF producer_target IS NULL THEN RAISE EXCEPTION 'Candidate Concept binding has no target'; END IF;
  RETURN producer_target;
 END IF;
 RETURN p_ref;
END $$;

-- Preserve the V18 payload shape and sorting. Only endpoint resolution changes.
CREATE OR REPLACE FUNCTION v1_candidate_projection_v2(p_set uuid,p_operation uuid) RETURNS jsonb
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
        v1_candidate_endpoint_identity_v19(p_set,op.id,op.source_ref_id) END,
     'targetConceptId',CASE WHEN kind='RELATION' THEN
        v1_candidate_endpoint_identity_v19(p_set,op.id,op.target_ref_id) END)));
 END LOOP;
 RETURN jsonb_build_object('schemaVersion',2,'graphId',set_row.graph_id,
  'changeSetId',p_set,'operationId',p_operation,
  'candidateRevision',root_op.candidate_revision,
  'sourceType',set_row.source_type,'sourceRef',set_row.source_ref,
  'sourceContext',set_row.source_context,'operations',operation_rows);
END $$;
