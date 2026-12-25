-- Assertion storage only. Formal Apply remains disabled until Knowledge history is integrated.
ALTER TABLE v1_evidence ADD COLUMN evidence_scope varchar(16) NOT NULL DEFAULT 'LEGACY_ENTITY';
DO $$ DECLARE target_name text; matches integer;
BEGIN
 SELECT count(*),min(conname) INTO matches,target_name FROM pg_constraint
 WHERE conrelid='v1_evidence'::regclass AND contype='c'
 AND position('concept_id' IN pg_get_constraintdef(oid))>0
 AND position('relation_id' IN pg_get_constraintdef(oid))>0;
 IF matches<>1 THEN RAISE EXCEPTION 'Expected one legacy Evidence target CHECK, found %',matches; END IF;
 EXECUTE format('ALTER TABLE v1_evidence DROP CONSTRAINT %I',target_name);
END $$;
ALTER TABLE v1_evidence ADD CONSTRAINT ck_v1_evidence_scope_target CHECK (
 (evidence_scope='LEGACY_ENTITY' AND ((concept_id IS NOT NULL)<>(relation_id IS NOT NULL))) OR
 (evidence_scope='GRAPH_SHARED' AND concept_id IS NULL AND relation_id IS NULL
  AND evidence_key IS NOT NULL AND nullif(btrim(locator),'') IS NOT NULL
  AND nullif(btrim(excerpt),'') IS NOT NULL));
ALTER TABLE v1_evidence ADD CONSTRAINT uq_v1_evidence_graph_scope UNIQUE(graph_id,id,evidence_scope);
CREATE INDEX idx_v1_evidence_scope_source ON v1_evidence(graph_id,evidence_scope,source_id);

CREATE TABLE v1_canonical_assertion (
 id uuid PRIMARY KEY,graph_id uuid NOT NULL,owner_user_id uuid NOT NULL,
 fact_type varchar(32) NOT NULL CHECK(fact_type='PROCESS'),description text,
 entity_version bigint NOT NULL DEFAULT 1 CHECK(entity_version>0),
 deleted_at timestamptz,created_at timestamptz NOT NULL DEFAULT now(),updated_at timestamptz NOT NULL DEFAULT now(),
 CONSTRAINT uq_v1_assertion_graph UNIQUE(graph_id,id),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id));
CREATE INDEX idx_v1_assertion_live ON v1_canonical_assertion(graph_id,id) WHERE deleted_at IS NULL;

CREATE TABLE v1_assertion_participant (
 id uuid PRIMARY KEY,graph_id uuid NOT NULL,assertion_id uuid NOT NULL,
 role varchar(16) NOT NULL CHECK(role IN ('ACTOR','TARGET','METHOD')),
 display_order integer NOT NULL CHECK(display_order>=0),
 identity_state varchar(16) NOT NULL CHECK(identity_state IN ('BOUND','UNRESOLVED')),
 concept_id uuid,mention_text text NOT NULL CHECK(length(btrim(mention_text))>0),removed_at timestamptz,
 CONSTRAINT ck_v1_participant_identity CHECK(
  (identity_state='BOUND' AND concept_id IS NOT NULL) OR
  (identity_state='UNRESOLVED' AND concept_id IS NULL)),
 CONSTRAINT uq_v1_participant_graph_assertion UNIQUE(graph_id,assertion_id,id),
 FOREIGN KEY(graph_id,assertion_id) REFERENCES v1_canonical_assertion(graph_id,id),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id));
CREATE UNIQUE INDEX uq_v1_participant_live_order ON v1_assertion_participant
 (graph_id,assertion_id,role,display_order) WHERE removed_at IS NULL;
CREATE INDEX idx_v1_participant_concept ON v1_assertion_participant(graph_id,concept_id) WHERE concept_id IS NOT NULL;

CREATE TABLE v1_participant_relation (
 id uuid PRIMARY KEY,graph_id uuid NOT NULL,assertion_id uuid NOT NULL,
 from_participant_id uuid NOT NULL,to_participant_id uuid NOT NULL,
 predicate varchar(24) NOT NULL CHECK(predicate IN ('COMPLEMENTS','PRECEDES')),
 removed_at timestamptz,CONSTRAINT ck_v1_participant_relation_no_self CHECK(from_participant_id<>to_participant_id),
 CONSTRAINT uq_v1_participant_relation_graph_assertion UNIQUE(graph_id,assertion_id,id),
 CONSTRAINT uq_v1_participant_relation_endpoints UNIQUE(graph_id,assertion_id,id,from_participant_id,to_participant_id),
 FOREIGN KEY(graph_id,assertion_id) REFERENCES v1_canonical_assertion(graph_id,id),
 FOREIGN KEY(graph_id,assertion_id,from_participant_id) REFERENCES v1_assertion_participant(graph_id,assertion_id,id),
 FOREIGN KEY(graph_id,assertion_id,to_participant_id) REFERENCES v1_assertion_participant(graph_id,assertion_id,id));
CREATE UNIQUE INDEX uq_v1_complements_live_pair ON v1_participant_relation
 (graph_id,assertion_id,LEAST(from_participant_id,to_participant_id),GREATEST(from_participant_id,to_participant_id))
 WHERE predicate='COMPLEMENTS' AND removed_at IS NULL;
CREATE UNIQUE INDEX uq_v1_precedes_live_direction ON v1_participant_relation
 (graph_id,assertion_id,from_participant_id,to_participant_id) WHERE predicate='PRECEDES' AND removed_at IS NULL;

CREATE TABLE v1_assertion_version (
 graph_id uuid NOT NULL,assertion_id uuid NOT NULL,entity_version bigint NOT NULL CHECK(entity_version>0),
 knowledge_revision bigint NOT NULL CHECK(knowledge_revision>=0),created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(graph_id,assertion_id,entity_version),
 FOREIGN KEY(graph_id,assertion_id) REFERENCES v1_canonical_assertion(graph_id,id));
CREATE INDEX idx_v1_assertion_version_revision ON v1_assertion_version(graph_id,knowledge_revision);
ALTER TABLE v1_canonical_assertion ADD CONSTRAINT fk_v1_assertion_current_version
 FOREIGN KEY(graph_id,id,entity_version) REFERENCES v1_assertion_version(graph_id,assertion_id,entity_version)
 DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE v1_assertion_version_participant (
 graph_id uuid NOT NULL,assertion_id uuid NOT NULL,entity_version bigint NOT NULL,participant_id uuid NOT NULL,
 PRIMARY KEY(graph_id,assertion_id,entity_version,participant_id),
 FOREIGN KEY(graph_id,assertion_id,entity_version) REFERENCES v1_assertion_version(graph_id,assertion_id,entity_version),
 FOREIGN KEY(graph_id,assertion_id,participant_id) REFERENCES v1_assertion_participant(graph_id,assertion_id,id));
CREATE TABLE v1_assertion_version_relation (
 graph_id uuid NOT NULL,assertion_id uuid NOT NULL,entity_version bigint NOT NULL,
 relation_id uuid NOT NULL,from_participant_id uuid NOT NULL,to_participant_id uuid NOT NULL,
 PRIMARY KEY(graph_id,assertion_id,entity_version,relation_id),
 FOREIGN KEY(graph_id,assertion_id,entity_version) REFERENCES v1_assertion_version(graph_id,assertion_id,entity_version),
 FOREIGN KEY(graph_id,assertion_id,relation_id,from_participant_id,to_participant_id)
  REFERENCES v1_participant_relation(graph_id,assertion_id,id,from_participant_id,to_participant_id),
 FOREIGN KEY(graph_id,assertion_id,entity_version,from_participant_id)
  REFERENCES v1_assertion_version_participant(graph_id,assertion_id,entity_version,participant_id),
 FOREIGN KEY(graph_id,assertion_id,entity_version,to_participant_id)
  REFERENCES v1_assertion_version_participant(graph_id,assertion_id,entity_version,participant_id));

-- Reserve operation vocabulary only; Java ChangeSet Apply still rejects Assertion operations in Batch 1.
DO $$ DECLARE target_name text; matches integer;
BEGIN
 SELECT count(*),min(conname) INTO matches,target_name FROM pg_constraint
 WHERE conrelid='v1_change_operation'::regclass AND contype='c'
 AND position('operation_type' IN pg_get_constraintdef(oid))>0;
 IF matches<>1 THEN RAISE EXCEPTION 'Expected one ChangeOperation type CHECK, found %',matches; END IF;
 EXECUTE format('ALTER TABLE v1_change_operation DROP CONSTRAINT %I',target_name);
END $$;
ALTER TABLE v1_change_operation ADD CONSTRAINT ck_v1_change_operation_type_v14 CHECK(operation_type IN
 ('CREATE_CONCEPT','UPDATE_CONCEPT','DELETE_CONCEPT','RESTORE_CONCEPT','BIND_CONCEPT',
  'CREATE_RELATION','UPDATE_RELATION','DELETE_RELATION','RESTORE_RELATION','RELATION_ENDPOINT_REBIND',
  'CREATE_ASSERTION','UPDATE_ASSERTION','DELETE_ASSERTION'));
ALTER TABLE v1_change_operation ADD CONSTRAINT uq_v1_operation_graph_set_id UNIQUE(graph_id,change_set_id,id);
ALTER TABLE v1_change_review_log ADD CONSTRAINT uq_v1_review_set_op_id UNIQUE(change_set_id,operation_id,id);
ALTER TABLE v1_change_apply_request ADD CONSTRAINT uq_v1_receipt_owner_request_graph_set
 UNIQUE(owner_user_id,request_id,graph_id,change_set_id);
ALTER TABLE v1_change_apply_request ADD CONSTRAINT fk_v1_receipt_graph_set
 FOREIGN KEY(graph_id,change_set_id) REFERENCES v1_graph_change_set(graph_id,id);
ALTER TABLE v1_change_apply_request ADD CONSTRAINT fk_v1_receipt_graph_owner
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id);
ALTER TABLE v1_change_audit_batch ADD CONSTRAINT uq_v1_audit_batch_graph_set_id UNIQUE(graph_id,change_set_id,id);
ALTER TABLE v1_change_audit_batch ADD CONSTRAINT uq_v1_audit_batch_apply_request UNIQUE(owner_user_id,apply_request_id);
ALTER TABLE v1_change_audit_batch ADD CONSTRAINT fk_v1_batch_receipt_scope
 FOREIGN KEY(owner_user_id,apply_request_id,graph_id,change_set_id)
 REFERENCES v1_change_apply_request(owner_user_id,request_id,graph_id,change_set_id);
ALTER TABLE v1_change_audit_item ADD CONSTRAINT uq_v1_audit_item_entity_ref
 UNIQUE(audit_batch_id,operation_id,id,entity_id);

-- Only decisions made after this migration use review_order for Assertion Binding.
CREATE SEQUENCE v1_change_review_order_seq;
ALTER TABLE v1_change_review_log ADD COLUMN review_order bigint;
WITH numbered AS (SELECT id,row_number() OVER(ORDER BY created_at,id) AS n FROM v1_change_review_log)
 UPDATE v1_change_review_log l SET review_order=n.n FROM numbered n WHERE l.id=n.id;
SELECT setval('v1_change_review_order_seq',
 (SELECT coalesce(max(review_order),0)+1 FROM v1_change_review_log),false);
ALTER TABLE v1_change_review_log ALTER COLUMN review_order SET DEFAULT nextval('v1_change_review_order_seq');
ALTER TABLE v1_change_review_log ALTER COLUMN review_order SET NOT NULL;
ALTER TABLE v1_change_review_log ADD CONSTRAINT uq_v1_review_order UNIQUE(review_order);
CREATE INDEX idx_v1_review_last_decision ON v1_change_review_log(change_set_id,operation_id,review_order DESC);

CREATE TABLE v1_assertion_evidence_binding (
 id uuid PRIMARY KEY,graph_id uuid NOT NULL,assertion_id uuid NOT NULL,entity_version bigint NOT NULL,
 evidence_id uuid NOT NULL,evidence_scope varchar(16) NOT NULL
  CHECK(evidence_scope IN ('LEGACY_ENTITY','GRAPH_SHARED')),
 participant_relation_id uuid,relation_type varchar(24) NOT NULL CHECK(relation_type IN
  ('DIRECT_SUPPORT','CONTEXTUAL_SUPPORT','QUALIFICATION','CONTRADICTION','MENTION','ATTRIBUTED_REPORT')),
 change_set_id uuid NOT NULL,operation_id uuid NOT NULL,review_log_id uuid NOT NULL,
 audit_batch_id uuid NOT NULL,audit_item_id uuid NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(graph_id,assertion_id,entity_version)
  REFERENCES v1_assertion_version(graph_id,assertion_id,entity_version),
 FOREIGN KEY(graph_id,evidence_id,evidence_scope) REFERENCES v1_evidence(graph_id,id,evidence_scope),
 FOREIGN KEY(graph_id,assertion_id,entity_version,participant_relation_id)
  REFERENCES v1_assertion_version_relation(graph_id,assertion_id,entity_version,relation_id),
 FOREIGN KEY(graph_id,change_set_id,operation_id) REFERENCES v1_change_operation(graph_id,change_set_id,id),
 FOREIGN KEY(change_set_id,operation_id,review_log_id) REFERENCES v1_change_review_log(change_set_id,operation_id,id),
 FOREIGN KEY(graph_id,change_set_id,audit_batch_id)
  REFERENCES v1_change_audit_batch(graph_id,change_set_id,id) DEFERRABLE INITIALLY DEFERRED,
 FOREIGN KEY(audit_batch_id,operation_id,audit_item_id,assertion_id)
  REFERENCES v1_change_audit_item(audit_batch_id,operation_id,id,entity_id) DEFERRABLE INITIALLY DEFERRED);
CREATE UNIQUE INDEX uq_v1_binding_fact ON v1_assertion_evidence_binding
 (graph_id,assertion_id,entity_version,evidence_id,relation_type) WHERE participant_relation_id IS NULL;
CREATE UNIQUE INDEX uq_v1_binding_relation ON v1_assertion_evidence_binding
 (graph_id,assertion_id,entity_version,participant_relation_id,evidence_id,relation_type)
 WHERE participant_relation_id IS NOT NULL;
CREATE INDEX idx_v1_binding_evidence ON v1_assertion_evidence_binding(graph_id,evidence_id);

CREATE FUNCTION v1_assertion_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION '% is append-only',TG_TABLE_NAME; END $$;
CREATE TRIGGER trg_v1_assertion_version_immutable BEFORE UPDATE OR DELETE ON v1_assertion_version
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_append_only();
CREATE TRIGGER trg_v1_version_participant_immutable BEFORE UPDATE OR DELETE ON v1_assertion_version_participant
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_append_only();
CREATE TRIGGER trg_v1_version_relation_immutable BEFORE UPDATE OR DELETE ON v1_assertion_version_relation
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_append_only();
CREATE TRIGGER trg_v1_binding_immutable BEFORE UPDATE OR DELETE ON v1_assertion_evidence_binding
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_append_only();

CREATE FUNCTION v1_assertion_root_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='INSERT' THEN
  IF NEW.entity_version<>1 THEN RAISE EXCEPTION 'Assertion must start at version 1'; END IF;
 ELSE
  IF NEW.entity_version NOT IN (OLD.entity_version,OLD.entity_version+1) THEN
   RAISE EXCEPTION 'Assertion version must advance by one'; END IF;
  IF (NEW.fact_type,NEW.description,NEW.deleted_at) IS DISTINCT FROM
     (OLD.fact_type,OLD.description,OLD.deleted_at) AND NEW.entity_version=OLD.entity_version THEN
   RAISE EXCEPTION 'Assertion change requires a new version'; END IF;
  IF (NEW.id,NEW.graph_id,NEW.owner_user_id) IS DISTINCT FROM
     (OLD.id,OLD.graph_id,OLD.owner_user_id) THEN RAISE EXCEPTION 'Assertion identity is immutable'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_assertion_root_version BEFORE INSERT OR UPDATE ON v1_canonical_assertion
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_root_version_guard();

CREATE FUNCTION v1_assertion_version_insert_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_version bigint;
BEGIN
 SELECT entity_version INTO current_version FROM v1_canonical_assertion
 WHERE graph_id=NEW.graph_id AND id=NEW.assertion_id FOR UPDATE;
 IF current_version IS NULL THEN RAISE EXCEPTION 'Assertion root missing'; END IF;
 IF NOT ((NEW.entity_version=1 AND current_version=1) OR
  (NEW.entity_version=current_version+1 AND EXISTS
   (SELECT 1 FROM v1_assertion_version WHERE graph_id=NEW.graph_id
    AND assertion_id=NEW.assertion_id AND entity_version=current_version))) THEN
  RAISE EXCEPTION 'Non-contiguous assertion version'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_assertion_version_insert BEFORE INSERT ON v1_assertion_version
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_version_insert_guard();
CREATE FUNCTION v1_assertion_version_commit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM v1_canonical_assertion WHERE graph_id=NEW.graph_id
  AND id=NEW.assertion_id AND entity_version>=NEW.entity_version) THEN
  RAISE EXCEPTION 'Orphan future assertion version'; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v1_assertion_version_committed AFTER INSERT ON v1_assertion_version
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION v1_assertion_version_commit_guard();

CREATE FUNCTION v1_assertion_participant_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'AssertionParticipant requires soft removal'; END IF;
 IF ROW(OLD.id,OLD.graph_id,OLD.assertion_id) IS DISTINCT FROM
    ROW(NEW.id,NEW.graph_id,NEW.assertion_id) THEN
  RAISE EXCEPTION 'AssertionParticipant identity is immutable'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_assertion_participant_identity BEFORE UPDATE OR DELETE ON v1_assertion_participant
 FOR EACH ROW EXECUTE FUNCTION v1_assertion_participant_identity_guard();

CREATE FUNCTION v1_participant_relation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN RAISE EXCEPTION 'ParticipantRelation requires soft removal'; END IF;
 IF ROW(OLD.id,OLD.graph_id,OLD.assertion_id,OLD.from_participant_id,
        OLD.to_participant_id,OLD.predicate) IS DISTINCT FROM
    ROW(NEW.id,NEW.graph_id,NEW.assertion_id,NEW.from_participant_id,
        NEW.to_participant_id,NEW.predicate) THEN
  RAISE EXCEPTION 'ParticipantRelation identity is immutable'; END IF;
 IF OLD.removed_at IS NOT NULL AND NEW.removed_at IS DISTINCT FROM OLD.removed_at THEN
  RAISE EXCEPTION 'Removed ParticipantRelation cannot be reactivated or rewritten'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_participant_relation_guard BEFORE UPDATE OR DELETE ON v1_participant_relation
 FOR EACH ROW EXECUTE FUNCTION v1_participant_relation_guard();

CREATE FUNCTION v1_shared_evidence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP='DELETE' THEN
  IF OLD.evidence_scope='GRAPH_SHARED' THEN RAISE EXCEPTION 'GRAPH_SHARED Evidence cannot be deleted'; END IF;
  RETURN OLD;
 END IF;
 IF OLD.evidence_scope IS DISTINCT FROM NEW.evidence_scope THEN RAISE EXCEPTION 'Evidence scope is immutable'; END IF;
 IF OLD.evidence_scope='GRAPH_SHARED' AND
  ROW(OLD.id,OLD.graph_id,OLD.source_id,OLD.concept_id,OLD.relation_id,
      OLD.locator,OLD.excerpt,OLD.chunk_id,OLD.start_offset,OLD.end_offset,
      OLD.page_number,OLD.section_path,OLD.evidence_key) IS DISTINCT FROM
  ROW(NEW.id,NEW.graph_id,NEW.source_id,NEW.concept_id,NEW.relation_id,
      NEW.locator,NEW.excerpt,NEW.chunk_id,NEW.start_offset,NEW.end_offset,
      NEW.page_number,NEW.section_path,NEW.evidence_key) THEN
  RAISE EXCEPTION 'GRAPH_SHARED Evidence source and anchor are immutable'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_shared_evidence_guard BEFORE UPDATE OR DELETE ON v1_evidence
 FOR EACH ROW EXECUTE FUNCTION v1_shared_evidence_guard();

CREATE FUNCTION v1_binding_review_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE latest_id uuid; latest_decision text; latest_source text; operation_status text;
        reviewer uuid; applied_owner uuid; version_revision bigint; applied_revision bigint;
BEGIN
 SELECT id,decision,decision_source,actor_user_id INTO latest_id,latest_decision,latest_source,reviewer
 FROM v1_change_review_log WHERE change_set_id=NEW.change_set_id AND operation_id=NEW.operation_id
 ORDER BY review_order DESC LIMIT 1;
 SELECT status INTO operation_status FROM v1_change_operation WHERE graph_id=NEW.graph_id
  AND change_set_id=NEW.change_set_id AND id=NEW.operation_id;
 SELECT owner_user_id,knowledge_revision_after INTO applied_owner,applied_revision
 FROM v1_change_audit_batch WHERE graph_id=NEW.graph_id AND change_set_id=NEW.change_set_id
  AND id=NEW.audit_batch_id;
 SELECT knowledge_revision INTO version_revision FROM v1_assertion_version
 WHERE graph_id=NEW.graph_id AND assertion_id=NEW.assertion_id
  AND entity_version=NEW.entity_version;
 IF latest_id IS DISTINCT FROM NEW.review_log_id OR latest_decision IS DISTINCT FROM 'APPROVED'
  OR latest_source IS DISTINCT FROM 'USER' OR operation_status IS DISTINCT FROM 'APPLIED'
  OR reviewer IS DISTINCT FROM applied_owner OR version_revision IS DISTINCT FROM applied_revision THEN
  RAISE EXCEPTION 'Binding lacks final effective human approval and applied operation'; END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_v1_binding_reviewed AFTER INSERT ON v1_assertion_evidence_binding
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION v1_binding_review_guard();

CREATE FUNCTION v1_binding_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE referenced boolean;
BEGIN
 IF TG_TABLE_NAME='v1_change_review_log' THEN
  SELECT EXISTS(SELECT 1 FROM v1_assertion_evidence_binding WHERE review_log_id=OLD.id) INTO referenced;
 ELSIF TG_TABLE_NAME='v1_change_audit_batch' THEN
  SELECT EXISTS(SELECT 1 FROM v1_assertion_evidence_binding WHERE audit_batch_id=OLD.id) INTO referenced;
 ELSIF TG_TABLE_NAME='v1_change_audit_item' THEN
  SELECT EXISTS(SELECT 1 FROM v1_assertion_evidence_binding WHERE audit_item_id=OLD.id) INTO referenced;
 ELSIF TG_TABLE_NAME='v1_change_operation' THEN
  SELECT EXISTS(SELECT 1 FROM v1_assertion_evidence_binding WHERE operation_id=OLD.id) INTO referenced;
 ELSE
  SELECT EXISTS(SELECT 1 FROM v1_change_audit_batch b
   JOIN v1_assertion_evidence_binding e ON e.audit_batch_id=b.id
   WHERE b.owner_user_id=OLD.owner_user_id AND b.apply_request_id=OLD.request_id) INTO referenced;
 END IF;
 IF referenced THEN RAISE EXCEPTION 'Referenced assertion audit record is immutable'; END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_binding_review_log_immutable BEFORE UPDATE OR DELETE ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_binding_audit_immutable();
CREATE TRIGGER trg_v1_binding_audit_batch_immutable BEFORE UPDATE OR DELETE ON v1_change_audit_batch
 FOR EACH ROW EXECUTE FUNCTION v1_binding_audit_immutable();
CREATE TRIGGER trg_v1_binding_audit_item_immutable BEFORE UPDATE OR DELETE ON v1_change_audit_item
 FOR EACH ROW EXECUTE FUNCTION v1_binding_audit_immutable();
CREATE TRIGGER trg_v1_binding_operation_immutable BEFORE UPDATE OR DELETE ON v1_change_operation
 FOR EACH ROW EXECUTE FUNCTION v1_binding_audit_immutable();
CREATE TRIGGER trg_v1_binding_receipt_immutable BEFORE UPDATE OR DELETE ON v1_change_apply_request
 FOR EACH ROW EXECUTE FUNCTION v1_binding_audit_immutable();
CREATE FUNCTION v1_review_after_binding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NEW.operation_id IS NOT NULL AND EXISTS(SELECT 1 FROM v1_assertion_evidence_binding
  WHERE change_set_id=NEW.change_set_id AND operation_id=NEW.operation_id) THEN
  RAISE EXCEPTION 'Cannot add review decision after an applied assertion Binding'; END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_v1_review_after_binding BEFORE INSERT ON v1_change_review_log
 FOR EACH ROW EXECUTE FUNCTION v1_review_after_binding_guard();
