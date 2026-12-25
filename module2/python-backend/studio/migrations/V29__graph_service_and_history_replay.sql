CREATE TABLE studio_graph_lifecycle_event (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 request_id uuid,
 action text NOT NULL CHECK (action IN ('CREATED','RENAMED','RECYCLED')),
 fingerprint char(64) NOT NULL,
 before_title text,
 after_title text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id),
 UNIQUE(owner_user_id,request_id)
);
CREATE INDEX studio_graph_lifecycle_graph_idx ON studio_graph_lifecycle_event(graph_id,created_at,id);

CREATE FUNCTION studio_history_state_at(p_graph uuid,p_domain text,p_revision bigint)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
DECLARE anchor bigint; state jsonb; entry record; expected bigint;
BEGIN
 SELECT revision,snapshot INTO anchor,state FROM v1_revision_checkpoint
 WHERE graph_id=p_graph AND domain=p_domain AND revision<=p_revision
 ORDER BY revision DESC LIMIT 1;
 IF NOT FOUND THEN RETURN NULL; END IF;
 expected:=anchor;
 FOR entry IN SELECT revision,patch FROM v1_revision_journal
   WHERE graph_id=p_graph AND domain=p_domain AND revision>anchor AND revision<=p_revision
   ORDER BY revision LOOP
  IF entry.revision<>expected+1 THEN RETURN NULL; END IF;
  state:=v1_history_apply_patch_sql(state,entry.patch,p_domain);
  expected:=entry.revision;
 END LOOP;
 IF expected<>p_revision THEN RETURN NULL; END IF;
 RETURN state;
END $$;
