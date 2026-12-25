ALTER TABLE studio_agent_step DROP CONSTRAINT studio_agent_step_status_check;
ALTER TABLE studio_agent_step
 ADD COLUMN blocked_by jsonb,
 ADD CHECK (status IN ('PENDING','RUNNING','RETRY_WAIT','SUCCEEDED','FAILED','BLOCKED')),
 ADD CHECK (CASE WHEN status='BLOCKED' THEN blocked_by IS NOT NULL AND
     jsonb_typeof(blocked_by)='object' AND blocked_by<>'{}'::jsonb
     ELSE blocked_by IS NULL END);
