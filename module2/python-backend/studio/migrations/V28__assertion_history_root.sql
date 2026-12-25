-- Replay only the requested Assertion root. Version membership and bindings
-- are already append-only in V14–V23 and are read from their version tables.
CREATE FUNCTION studio_assertion_history_root(p_graph uuid, p_assertion uuid, p_revision bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE anchor bigint; root jsonb; next_root jsonb; entry record; expected bigint;
BEGIN
 SELECT c.revision, (SELECT value FROM jsonb_array_elements(coalesce(c.snapshot->'assertions','[]'::jsonb))
                     WHERE value->>'id'=p_assertion::text)
 INTO anchor, root FROM v1_revision_checkpoint c
 WHERE c.graph_id=p_graph AND c.domain='KNOWLEDGE' AND c.revision<=p_revision
 ORDER BY c.revision DESC LIMIT 1;
 IF NOT FOUND THEN RETURN NULL; END IF;
 expected:=anchor;
 FOR entry IN SELECT revision,patch->'assertions' AS patch FROM v1_revision_journal
   WHERE graph_id=p_graph AND domain='KNOWLEDGE' AND revision>anchor AND revision<=p_revision
   ORDER BY revision LOOP
  IF entry.revision<>expected+1 THEN RETURN NULL; END IF;
  IF (entry.patch->'removes') ? p_assertion::text THEN root:=NULL; END IF;
  SELECT value INTO next_root FROM jsonb_array_elements(coalesce(entry.patch->'upserts','[]'::jsonb))
   WHERE value->>'id'=p_assertion::text;
  IF FOUND THEN root:=next_root; END IF;
  expected:=entry.revision;
 END LOOP;
 IF expected<>p_revision THEN RETURN NULL; END IF;
 RETURN root;
END $$;
