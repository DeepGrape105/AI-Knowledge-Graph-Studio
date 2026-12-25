-- Keep the V9 head snapshot as a verified anchor. Later revisions advance only
-- the small revision field; the nearest periodic checkpoint bounds replay.
-- No V7/V8/V9 checkpoint or history source is removed.
ALTER TABLE v1_revision_head ADD COLUMN snapshot_revision bigint;
UPDATE v1_revision_head SET snapshot_revision=revision;
ALTER TABLE v1_revision_head ALTER COLUMN snapshot_revision SET NOT NULL;
ALTER TABLE v1_revision_head ALTER COLUMN snapshot_revision SET DEFAULT 0;
ALTER TABLE v1_revision_head ADD CONSTRAINT ck_v1_head_anchor
 CHECK(snapshot_revision>=0 AND snapshot_revision<=revision);

CREATE FUNCTION v1_history_apply_patch_sql(p_state jsonb,p_patch jsonb,p_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE field_name text; key_name text; kept jsonb; upserts jsonb; removes jsonb;
BEGIN
 FOR field_name IN SELECT unnest(CASE p_domain
   WHEN 'KNOWLEDGE' THEN ARRAY['concepts','relations','evidence']
   WHEN 'ANNOTATION' THEN ARRAY['annotations']
   WHEN 'VIEW' THEN ARRAY['positions'] ELSE ARRAY[]::text[] END) LOOP
  key_name:=CASE WHEN field_name IN ('annotations','positions') THEN 'conceptId' ELSE 'id' END;
  upserts:=COALESCE(p_patch->field_name->'upserts','[]'::jsonb);
  removes:=COALESCE(p_patch->field_name->'removes','[]'::jsonb);
  SELECT COALESCE(jsonb_agg(row.value ORDER BY row.ordinality),'[]'::jsonb) INTO kept
   FROM jsonb_array_elements(COALESCE(p_state->field_name,'[]'::jsonb)) WITH ORDINALITY row(value,ordinality)
   WHERE NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(removes) r(id)
     WHERE r.id=row.value->>key_name)
    AND NOT EXISTS(SELECT 1 FROM jsonb_array_elements(upserts) u(value)
     WHERE u.value->>key_name=row.value->>key_name);
  p_state:=jsonb_set(p_state,ARRAY[field_name],kept||upserts,true);
 END LOOP;
 RETURN p_state;
END $$;

CREATE OR REPLACE FUNCTION v1_record_revision(p_graph uuid,p_owner uuid,p_domain text,p_old bigint,p_new bigint)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE before_state jsonb; after_state jsonb; head_revision bigint; anchor bigint;
 checkpoint_revision bigint; checkpoint_state jsonb; item record; expected bigint;
BEGIN
 IF p_new<>p_old+1 THEN RAISE EXCEPTION 'Non-contiguous % revision: % -> %',p_domain,p_old,p_new; END IF;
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
   WHERE graph_id=p_graph AND domain=p_domain AND revision>anchor AND revision<=p_old
   ORDER BY revision LOOP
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
