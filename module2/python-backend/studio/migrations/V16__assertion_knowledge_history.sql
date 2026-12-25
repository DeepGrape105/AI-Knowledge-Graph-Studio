-- V16 extends V9/V10 Knowledge history. Earlier checkpoints are immutable.
-- The guard is intentionally local to the Flyway target schema.
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM v1_canonical_assertion)
    OR EXISTS (SELECT 1 FROM v1_assertion_participant)
    OR EXISTS (SELECT 1 FROM v1_participant_relation)
    OR EXISTS (SELECT 1 FROM v1_assertion_version)
    OR EXISTS (SELECT 1 FROM v1_assertion_version_participant)
    OR EXISTS (SELECT 1 FROM v1_assertion_version_relation)
    OR EXISTS (SELECT 1 FROM v1_assertion_evidence_binding) THEN
  RAISE EXCEPTION 'V16_UNTRACED_ASSERTION: target schema contains pre-history Assertion data';
 END IF;
END $$;

-- Preserve the V15 implementations for the three existing revision domains.
-- New Knowledge fields are composed around them; no old checkpoint is updated.
ALTER FUNCTION v1_history_state(uuid,text) RENAME TO v1_history_state_v15;
CREATE FUNCTION v1_history_state(p_graph uuid,p_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE base jsonb; roots jsonb; participants jsonb; relations jsonb; bindings jsonb;
BEGIN
 base:=v1_history_state_v15(p_graph,p_domain);
 IF p_domain<>'KNOWLEDGE' THEN RETURN base; END IF;
 SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'id',a.id,'graphId',a.graph_id,'factType',a.fact_type,'description',a.description,
  'entityVersion',a.entity_version,'knowledgeRevision',v.knowledge_revision,
  'deleted',a.deleted_at IS NOT NULL,'deletedAt',a.deleted_at) ORDER BY a.id),'[]'::jsonb)
 INTO roots
 FROM v1_canonical_assertion a
 JOIN v1_assertion_version v ON v.graph_id=a.graph_id AND v.assertion_id=a.id
  AND v.entity_version=a.entity_version
 WHERE a.graph_id=p_graph;
 SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'id',p.id,'assertionId',p.assertion_id,'entityVersion',m.entity_version,
  'role',p.role,'conceptId',p.concept_id,'identityState',p.identity_state,
  'mentionText',p.mention_text,'displayOrder',p.display_order)
  ORDER BY p.assertion_id,p.id),'[]'::jsonb) INTO participants
 FROM v1_canonical_assertion a
 JOIN v1_assertion_version_participant m ON m.graph_id=a.graph_id
  AND m.assertion_id=a.id AND m.entity_version=a.entity_version
 JOIN v1_assertion_participant p ON p.graph_id=m.graph_id
  AND p.assertion_id=m.assertion_id AND p.id=m.participant_id
 WHERE a.graph_id=p_graph;
 SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'id',m.relation_id,'assertionId',m.assertion_id,'entityVersion',m.entity_version,
  'predicate',m.predicate,'fromParticipantId',m.from_participant_id,
  'toParticipantId',m.to_participant_id) ORDER BY m.assertion_id,m.relation_id),
  '[]'::jsonb) INTO relations
 FROM v1_canonical_assertion a
 JOIN v1_assertion_version_relation m ON m.graph_id=a.graph_id
  AND m.assertion_id=a.id AND m.entity_version=a.entity_version
 WHERE a.graph_id=p_graph;
 SELECT COALESCE(jsonb_agg(jsonb_build_object(
  'id',b.id,'assertionId',b.assertion_id,'entityVersion',b.entity_version,
  'evidenceId',b.evidence_id,'evidenceScope',b.evidence_scope,
  'participantRelationId',b.participant_relation_id,'relationType',b.relation_type,
  'changeSetId',b.change_set_id,'operationId',b.operation_id,
  'reviewLogId',b.review_log_id,'reviewerUserId',l.actor_user_id,
  'auditBatchId',b.audit_batch_id,'auditItemId',b.audit_item_id,
  'applyRequestId',ab.apply_request_id) ORDER BY b.assertion_id,b.id),
  '[]'::jsonb) INTO bindings
 FROM v1_canonical_assertion a
 JOIN v1_assertion_evidence_binding b ON b.graph_id=a.graph_id
  AND b.assertion_id=a.id AND b.entity_version=a.entity_version
 JOIN v1_change_review_log l ON l.id=b.review_log_id
 JOIN v1_change_audit_batch ab ON ab.id=b.audit_batch_id
 WHERE a.graph_id=p_graph;
 RETURN base||jsonb_build_object(
  'assertions',roots,'assertionParticipants',participants,
  'participantRelations',relations,'assertionBindings',bindings);
END $$;

ALTER FUNCTION v1_history_diff(jsonb,jsonb,text) RENAME TO v1_history_diff_v15;
CREATE FUNCTION v1_history_diff(p_before jsonb,p_after jsonb,p_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE result jsonb; field_name text; old_rows jsonb; new_rows jsonb;
 upserts jsonb; removes jsonb; before_rows jsonb;
BEGIN
 result:=v1_history_diff_v15(p_before,p_after,p_domain);
 IF p_domain<>'KNOWLEDGE' THEN RETURN result; END IF;
 FOREACH field_name IN ARRAY ARRAY[
  'assertions','assertionParticipants','participantRelations','assertionBindings'] LOOP
  old_rows:=COALESCE(p_before->field_name,'[]'::jsonb);
  new_rows:=COALESCE(p_after->field_name,'[]'::jsonb);
  SELECT COALESCE(jsonb_agg(n.value),'[]'::jsonb) INTO upserts
  FROM jsonb_array_elements(new_rows) n
  WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(old_rows) o
   WHERE o.value->>'id'=n.value->>'id' AND o.value=n.value);
  SELECT COALESCE(jsonb_agg(o.value->>'id'),'[]'::jsonb) INTO removes
  FROM jsonb_array_elements(old_rows) o
  WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(new_rows) n
   WHERE n.value->>'id'=o.value->>'id');
  SELECT COALESCE(jsonb_agg(o.value),'[]'::jsonb) INTO before_rows
  FROM jsonb_array_elements(old_rows) o
  WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements(new_rows) n
   WHERE n.value->>'id'=o.value->>'id' AND n.value=o.value);
  result:=result||jsonb_build_object(field_name,jsonb_build_object(
   'before',before_rows,'upserts',upserts,'removes',removes));
 END LOOP;
 RETURN result;
END $$;

ALTER FUNCTION v1_history_apply_patch_sql(jsonb,jsonb,text)
 RENAME TO v1_history_apply_patch_sql_v15;
CREATE FUNCTION v1_history_apply_patch_sql(p_state jsonb,p_patch jsonb,p_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE field_name text; kept jsonb; upserts jsonb; removes jsonb;
BEGIN
 p_state:=v1_history_apply_patch_sql_v15(p_state,p_patch,p_domain);
 IF p_domain<>'KNOWLEDGE' THEN RETURN p_state; END IF;
 FOREACH field_name IN ARRAY ARRAY[
  'assertions','assertionParticipants','participantRelations','assertionBindings'] LOOP
  upserts:=COALESCE(p_patch->field_name->'upserts','[]'::jsonb);
  removes:=COALESCE(p_patch->field_name->'removes','[]'::jsonb);
  SELECT COALESCE(jsonb_agg(row.value ORDER BY row.ordinality),'[]'::jsonb)
   INTO kept
  FROM jsonb_array_elements(COALESCE(p_state->field_name,'[]'::jsonb))
   WITH ORDINALITY row(value,ordinality)
  WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(removes) r(id)
   WHERE r.id=row.value->>'id')
   AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(upserts) u(value)
   WHERE u.value->>'id'=row.value->>'id');
  p_state:=jsonb_set(p_state,ARRAY[field_name],kept||upserts,true);
 END LOOP;
 RETURN p_state;
END $$;

-- Refresh the V10 recorder's dependencies after replacing the three projection
-- functions. The Head remains a bounded anchor and is not rewritten per edit.
CREATE OR REPLACE FUNCTION v1_record_revision(
 p_graph uuid,p_owner uuid,p_domain text,p_old bigint,p_new bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE before_state jsonb; after_state jsonb; head_revision bigint; anchor bigint;
 checkpoint_revision bigint; checkpoint_state jsonb; item record; expected bigint;
BEGIN
 IF p_new<>p_old+1 THEN
  RAISE EXCEPTION 'Non-contiguous % revision: % -> %',p_domain,p_old,p_new;
 END IF;
 SELECT revision,snapshot_revision,snapshot INTO head_revision,anchor,before_state
 FROM v1_revision_head WHERE graph_id=p_graph AND domain=p_domain FOR UPDATE;
 IF NOT FOUND OR head_revision<>p_old THEN
  RAISE EXCEPTION 'History head mismatch for graph % domain %',p_graph,p_domain;
 END IF;
 SELECT revision,snapshot INTO checkpoint_revision,checkpoint_state
 FROM v1_revision_checkpoint WHERE graph_id=p_graph AND domain=p_domain
  AND revision>anchor AND revision<=p_old ORDER BY revision DESC LIMIT 1;
 IF FOUND THEN anchor:=checkpoint_revision; before_state:=checkpoint_state; END IF;
 expected:=anchor;
 FOR item IN SELECT revision,patch FROM v1_revision_journal
  WHERE graph_id=p_graph AND domain=p_domain AND revision>anchor
   AND revision<=p_old ORDER BY revision LOOP
  IF item.revision<>expected+1 THEN RAISE EXCEPTION 'History gap at %',expected+1; END IF;
  before_state:=v1_history_apply_patch_sql(before_state,item.patch,p_domain);
  expected:=item.revision;
 END LOOP;
 IF expected<>p_old THEN RAISE EXCEPTION 'History gap at %',expected+1; END IF;
 after_state:=v1_history_state(p_graph,p_domain);
 INSERT INTO v1_revision_journal(graph_id,owner_user_id,domain,revision,patch)
 VALUES(p_graph,p_owner,p_domain,p_new,v1_history_diff(before_state,after_state,p_domain));
 UPDATE v1_revision_head SET revision=p_new WHERE graph_id=p_graph AND domain=p_domain;
 IF p_new%64=0 THEN
  INSERT INTO v1_revision_checkpoint(graph_id,owner_user_id,domain,revision,snapshot)
  VALUES(p_graph,p_owner,p_domain,p_new,after_state);
 END IF;
END $$;
