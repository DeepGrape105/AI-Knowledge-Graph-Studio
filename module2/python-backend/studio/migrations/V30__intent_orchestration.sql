ALTER TABLE studio_agent_task ADD COLUMN parent_task_id uuid;
ALTER TABLE studio_agent_task ADD UNIQUE (chat_id, id);
ALTER TABLE studio_agent_task ADD FOREIGN KEY (chat_id, parent_task_id)
 REFERENCES studio_agent_task(chat_id, id);
ALTER TABLE studio_agent_task ADD CHECK (parent_task_id <> id);

CREATE FUNCTION studio_freeze_finalized_task() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status = 'FINALIZED' AND NEW IS DISTINCT FROM OLD THEN
  RAISE EXCEPTION 'Finalized task is immutable' USING ERRCODE = '23514';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER studio_freeze_finalized_task BEFORE UPDATE ON studio_agent_task
 FOR EACH ROW EXECUTE FUNCTION studio_freeze_finalized_task();

ALTER TABLE studio_task_revision ADD COLUMN attachment_message_id uuid REFERENCES studio_attachment(message_id);
ALTER TABLE studio_task_revision ADD CHECK (attachment_message_id IS NULL OR attachment_message_id = message_id);
UPDATE studio_task_revision v SET attachment_message_id = a.message_id
 FROM studio_attachment a, studio_agent_task t
 WHERE a.message_id = v.message_id AND t.id = v.task_id AND t.intent = 'DOCUMENT';
CREATE INDEX studio_task_revision_attachment_idx ON studio_task_revision(attachment_message_id)
 WHERE attachment_message_id IS NOT NULL;
