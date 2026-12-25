-- V23: after partial Apply, the approved Assertion snapshot includes the producer's live Concept fact.
-- Read-only Assertion extension to V2. Existing Concept/Relation V2 projection and
-- historic review snapshots are deliberately unchanged. Formal review stays disabled.
CREATE OR REPLACE FUNCTION v1_candidate_projection_assertion_v21(p_set uuid,p_operation uuid)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE base jsonb; payload jsonb; v_graph_id uuid; root_op v1_change_operation%ROWTYPE;
 target jsonb; member jsonb; citation jsonb; plans jsonb:='[]'::jsonb;
 evidence_rows jsonb:='[]'::jsonb; concept_fact jsonb; evidence_fact jsonb;
 reference_kind text; planned_id uuid; temp_id uuid; producer_id uuid;
 producer_count integer; producer_type text;
BEGIN
 base:=v1_candidate_projection_v2(p_set,p_operation);
 SELECT o.* INTO root_op FROM v1_change_operation o
  WHERE o.change_set_id=p_set AND o.id=p_operation;
 IF root_op.operation_type NOT IN ('CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION') THEN
  RAISE EXCEPTION 'Assertion projection requires an Assertion operation'; END IF;
 SELECT s.graph_id INTO v_graph_id FROM v1_graph_change_set s WHERE s.id=p_set;
 payload:=root_op.proposed_fields;
 IF root_op.target_entity_id IS NOT NULL THEN
  SELECT jsonb_build_object('id',a.id,'entityVersion',a.entity_version,
   'factType',a.fact_type,'description',a.description,'deleted',a.deleted_at IS NOT NULL)
   INTO target FROM v1_canonical_assertion a
   WHERE a.graph_id=v_graph_id AND a.id=root_op.target_entity_id;
  IF target IS NULL THEN RAISE EXCEPTION 'Assertion target is unavailable'; END IF;
 END IF;
 FOR member IN SELECT value FROM jsonb_array_elements(coalesce(payload->'participants','[]'::jsonb)) LOOP
  reference_kind:=member #>> '{conceptRef,kind}';
  concept_fact:=NULL; planned_id:=NULL; temp_id:=NULL; producer_id:=NULL;
  IF reference_kind='EXISTING_CONCEPT' THEN
   planned_id:=(member #>> '{conceptRef,conceptId}')::uuid;
   SELECT jsonb_build_object('id',c.id,'entityVersion',c.entity_version,
    'label',c.label,'definition',c.definition,'disambiguation',c.disambiguation,
    'deleted',c.deleted_at IS NOT NULL) INTO concept_fact
    FROM v1_concept c WHERE c.graph_id=v_graph_id AND c.id=planned_id;
   IF concept_fact IS NULL THEN RAISE EXCEPTION 'Assertion Concept is unavailable in this Graph'; END IF;
  ELSIF reference_kind='PRODUCED_CONCEPT' THEN
   temp_id:=(member #>> '{conceptRef,tempEntityId}')::uuid;
   producer_id:=(member #>> '{conceptRef,producerOperationId}')::uuid;
   SELECT count(*),min(o.operation_type) INTO producer_count,producer_type
    FROM v1_change_operation o WHERE o.change_set_id=p_set AND o.temp_entity_id=temp_id
    AND o.operation_type IN ('CREATE_CONCEPT','BIND_CONCEPT');
   IF producer_count<>1 OR producer_type<>'CREATE_CONCEPT'
      OR NOT EXISTS (SELECT 1 FROM v1_change_operation o WHERE o.change_set_id=p_set
       AND o.id=producer_id AND o.temp_entity_id=temp_id AND o.operation_type='CREATE_CONCEPT')
      OR NOT EXISTS (SELECT 1 FROM jsonb_array_elements(base->'operations') AS row
       WHERE row->>'id'=producer_id::text) THEN
    RAISE EXCEPTION 'Assertion Concept producer is absent or outside closure'; END IF;
   planned_id:=temp_id;
   IF EXISTS (SELECT 1 FROM v1_change_operation o WHERE o.change_set_id=p_set
       AND o.id=producer_id AND o.status='APPLIED') THEN
    SELECT jsonb_build_object('id',c.id,'entityVersion',c.entity_version,
     'label',c.label,'definition',c.definition,'disambiguation',c.disambiguation,
     'deleted',c.deleted_at IS NOT NULL) INTO concept_fact
     FROM v1_concept c WHERE c.graph_id=v_graph_id AND c.id=planned_id;
    IF concept_fact IS NULL OR concept_fact->'deleted'='true'::jsonb THEN
     RAISE EXCEPTION 'Produced Assertion Concept is unavailable or deleted'; END IF;
   END IF;
  ELSIF reference_kind IS DISTINCT FROM 'UNRESOLVED' THEN
   RAISE EXCEPTION 'Unknown Assertion Participant identity';
  END IF;
  plans:=plans||jsonb_build_array(jsonb_build_object(
   'participantId',member->'id','kind',reference_kind,'tempEntityId',temp_id,
   'producerOperationId',producer_id,'plannedConceptId',planned_id,
   'conceptFact',concept_fact));
 END LOOP;
 FOR citation IN SELECT value FROM jsonb_array_elements(coalesce(payload->'evidenceBindings','[]'::jsonb)) LOOP
  SELECT jsonb_build_object('exists',true,'id',e.id,'evidenceScope',e.evidence_scope,
   'sourceId',e.source_id,'conceptId',e.concept_id,'relationId',e.relation_id,
   'evidenceKey',e.evidence_key,'locator',e.locator,'excerpt',e.excerpt,
   'verificationStatus',e.verification_status,'chunkId',e.chunk_id,
   'startOffset',e.start_offset,'endOffset',e.end_offset,'pageNumber',e.page_number,
   'sectionPath',e.section_path,'supportType',e.support_type,
   'sourceKind',s.source_kind,'sourceRef',s.source_ref,'sourceMetadata',s.metadata,
   'payloadState',CASE WHEN d.id IS NULL THEN 'NO_DOCUMENT'
    WHEN d.payload_purged_at IS NULL THEN 'AVAILABLE' ELSE 'PURGED' END)
   INTO evidence_fact FROM v1_evidence e
   JOIN v1_source_document s ON s.graph_id=e.graph_id AND s.id=e.source_id
   LEFT JOIN v1_document_import d ON d.graph_id=e.graph_id AND d.id=e.source_id
   WHERE e.graph_id=v_graph_id AND e.id=(citation->>'evidenceId')::uuid;
  IF evidence_fact IS NULL THEN evidence_fact:='{"exists":false}'::jsonb; END IF;
  evidence_rows:=evidence_rows||jsonb_build_array(jsonb_build_object(
   'evidenceId',citation->'evidenceId','evidenceScope',citation->'evidenceScope',
   'participantRelationId',citation->'participantRelationId',
   'relationType',citation->'relationType','evidenceFact',evidence_fact));
 END LOOP;
 RETURN base||jsonb_build_object('assertionContext',jsonb_build_object(
  'assertionTarget',target,'participants',plans,'evidence',evidence_rows));
END $$;

-- A proof must hold a row lock on every already-applied producer Concept.
-- Under REPEATABLE READ a concurrent update causes a serialization failure.
CREATE FUNCTION v1_assertion_applied_producer_lock_v23() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE concept_id uuid; producer_id uuid; producer_status text; applied_id uuid;
BEGIN
 FOR concept_id,producer_id IN
  SELECT DISTINCT (p #>> '{conceptRef,tempEntityId}')::uuid,
   (p #>> '{conceptRef,producerOperationId}')::uuid
  FROM v1_change_operation o,
   LATERAL jsonb_array_elements(coalesce(o.proposed_fields->'participants','[]'::jsonb)) p
  WHERE o.graph_id=NEW.graph_id AND o.change_set_id=NEW.change_set_id
   AND o.id=NEW.operation_id AND p #>> '{conceptRef,kind}'='PRODUCED_CONCEPT'
  ORDER BY 1,2
 LOOP
  SELECT status,applied_entity_id INTO producer_status,applied_id
   FROM v1_change_operation WHERE graph_id=NEW.graph_id
    AND change_set_id=NEW.change_set_id AND id=producer_id;
  IF producer_status='APPLIED' THEN
   IF applied_id IS DISTINCT FROM concept_id THEN
    RAISE EXCEPTION 'Applied producer identity differs from approved plan'; END IF;
   PERFORM 1 FROM v1_concept WHERE graph_id=NEW.graph_id AND id=concept_id
    AND deleted_at IS NULL FOR SHARE;
   IF NOT FOUND THEN RAISE EXCEPTION 'Produced Assertion Concept is unavailable'; END IF;
  END IF;
 END LOOP;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v23_assertion_applied_producer_lock
 BEFORE INSERT ON v1_assertion_apply_proof FOR EACH ROW
 EXECUTE FUNCTION v1_assertion_applied_producer_lock_v23();
