CREATE TABLE studio_chat (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 title text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY (graph_id, owner_user_id) REFERENCES v1_graph(id, owner_user_id)
);
CREATE INDEX studio_chat_graph_idx ON studio_chat(graph_id, created_at, id);

CREATE TABLE studio_agent_task (
 id uuid PRIMARY KEY,
 chat_id uuid NOT NULL REFERENCES studio_chat(id),
 intent text NOT NULL CHECK (intent IN ('BRAINSTORM', 'NEW_TASK', 'DOCUMENT', 'RESTORE')),
 status text NOT NULL CHECK (status IN ('WORKING', 'REVIEW', 'FAILED', 'FINALIZED')),
 revision integer NOT NULL CHECK (revision > 0),
 deferred_revision integer CHECK (deferred_revision > revision),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX studio_agent_task_chat_idx ON studio_agent_task(chat_id, created_at, id);

CREATE TABLE studio_chat_message (
 id uuid PRIMARY KEY,
 chat_id uuid NOT NULL REFERENCES studio_chat(id),
 request_id uuid,
 role text NOT NULL CHECK (role IN ('user', 'assistant')),
 content text NOT NULL,
 intent text NOT NULL,
 fingerprint text,
 response jsonb,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(chat_id, request_id)
);
CREATE INDEX studio_chat_message_chat_idx ON studio_chat_message(chat_id, created_at, id);

CREATE TABLE studio_task_revision (
 task_id uuid NOT NULL REFERENCES studio_agent_task(id),
 number integer NOT NULL CHECK (number > 0),
 message_id uuid NOT NULL REFERENCES studio_chat_message(id),
 instructions jsonb NOT NULL CHECK (jsonb_typeof(instructions) = 'array'),
 base_knowledge_revision bigint NOT NULL CHECK (base_knowledge_revision >= 0),
 mode text NOT NULL CHECK (mode IN ('START', 'STEER', 'RESTART', 'DEFER')),
 PRIMARY KEY (task_id, number)
);
ALTER TABLE studio_agent_task ADD FOREIGN KEY (id, revision)
 REFERENCES studio_task_revision(task_id, number) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE studio_agent_task ADD FOREIGN KEY (id, deferred_revision)
 REFERENCES studio_task_revision(task_id, number) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE studio_agent_run (
 id uuid PRIMARY KEY,
 task_id uuid NOT NULL REFERENCES studio_agent_task(id),
 revision integer NOT NULL,
 status text NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'DONE', 'FAILED', 'SUPERSEDED')),
 generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
 attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
 lease_owner uuid,
 lease_until timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY (task_id, revision) REFERENCES studio_task_revision(task_id, number),
 CHECK ((status = 'RUNNING') = (lease_until IS NOT NULL AND lease_owner IS NOT NULL)),
 CHECK ((lease_until IS NULL) = (lease_owner IS NULL))
);
CREATE UNIQUE INDEX studio_run_active_idx ON studio_agent_run(task_id)
 WHERE status IN ('QUEUED', 'RUNNING');
CREATE INDEX studio_run_queue_idx ON studio_agent_run(created_at, id)
 WHERE status IN ('QUEUED', 'RUNNING');

CREATE TABLE studio_change_set (
 id uuid PRIMARY KEY,
 task_id uuid NOT NULL REFERENCES studio_agent_task(id),
 revision integer NOT NULL,
 run_id uuid REFERENCES studio_agent_run(id),
 base_knowledge_revision bigint NOT NULL CHECK (base_knowledge_revision >= 0),
 operations jsonb NOT NULL CHECK (jsonb_typeof(operations) = 'array'),
 snapshot_hash char(64) NOT NULL,
 status text NOT NULL CHECK (status IN ('PENDING', 'SUPERSEDED', 'FINALIZED')),
 FOREIGN KEY (task_id, revision) REFERENCES studio_task_revision(task_id, number),
 UNIQUE (task_id, revision)
);
CREATE UNIQUE INDEX studio_candidate_active_idx ON studio_change_set(task_id) WHERE status = 'PENDING';
CREATE FUNCTION studio_freeze_candidate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status <> 'PENDING' OR NEW.status NOT IN ('SUPERSEDED', 'FINALIZED')
    OR (to_jsonb(OLD) - 'status') IS DISTINCT FROM (to_jsonb(NEW) - 'status') THEN
  RAISE EXCEPTION 'Candidate snapshot is immutable';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER studio_freeze_candidate BEFORE UPDATE ON studio_change_set
 FOR EACH ROW EXECUTE FUNCTION studio_freeze_candidate();

CREATE TABLE studio_finalize_receipt (
 change_set_id uuid PRIMARY KEY REFERENCES studio_change_set(id),
 chat_id uuid NOT NULL REFERENCES studio_chat(id),
 request_id uuid NOT NULL,
 fingerprint char(64) NOT NULL,
 snapshot_hash char(64) NOT NULL,
 decisions jsonb NOT NULL CHECK (jsonb_typeof(decisions) = 'object'),
 result_knowledge_revision bigint NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (chat_id, request_id)
);

CREATE TABLE studio_event_log (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 chat_id uuid NOT NULL REFERENCES studio_chat(id),
 event_type text NOT NULL,
 payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX studio_event_chat_idx ON studio_event_log(chat_id, id);
