ALTER TABLE studio_agent_task DROP CONSTRAINT studio_agent_task_status_check;
ALTER TABLE studio_agent_task ADD CONSTRAINT studio_agent_task_status_check
 CHECK (status IN ('WORKING','REVIEW','FAILED','FINALIZED','RESPONDED'));

ALTER TABLE studio_agent_run
 ADD COLUMN outcome text CHECK (outcome IN ('CANDIDATES','NO_CHANGE','NEED_CLARIFICATION','INSUFFICIENT_EVIDENCE')),
 ADD COLUMN outcome_message text,
 ADD CHECK (outcome IS NULL OR status='DONE'),
 ADD CHECK (CASE WHEN outcome IS NULL OR outcome='CANDIDATES' THEN outcome_message IS NULL
                 ELSE outcome_message IS NOT NULL AND length(btrim(outcome_message)) BETWEEN 1 AND 600 END);
