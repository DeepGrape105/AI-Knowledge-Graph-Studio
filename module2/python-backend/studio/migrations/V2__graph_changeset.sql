-- GraphChangeSet candidate review and atomic apply. V1 tables remain unchanged.
CREATE TABLE v1_graph_change_set (
 id uuid PRIMARY KEY,
 graph_id uuid NOT NULL,
 owner_user_id uuid NOT NULL,
 source_type varchar(32) NOT NULL CHECK(source_type IN ('FIXTURE','KEYWORD_AGENT','TEXT_AGENT','MANUAL_IMPORT')),
 source_ref text,
 source_context jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(source_context)='object'),
 status varchar(24) NOT NULL DEFAULT 'PENDING'
   CHECK(status IN ('PENDING','IN_REVIEW','READY','PARTIALLY_APPLIED','APPLIED','CONFLICT','REJECTED')),
 base_knowledge_revision bigint NOT NULL CHECK(base_knowledge_revision>=0),
 reviewer_report jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(reviewer_report)='object'),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 CONSTRAINT uq_v1_changeset_graph UNIQUE(graph_id,id),
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id)
);
CREATE INDEX idx_v1_changeset_graph_status ON v1_graph_change_set(graph_id,status,created_at DESC);
CREATE INDEX idx_v1_changeset_owner ON v1_graph_change_set(owner_user_id,created_at DESC);

CREATE TABLE v1_change_operation (
 id uuid PRIMARY KEY,
 change_set_id uuid NOT NULL,
 graph_id uuid NOT NULL,
 ordinal integer NOT NULL CHECK(ordinal>=0),
 operation_type varchar(32) NOT NULL CHECK(operation_type IN (
   'CREATE_CONCEPT','UPDATE_CONCEPT','DELETE_CONCEPT','BIND_CONCEPT',
   'CREATE_RELATION','UPDATE_RELATION','DELETE_RELATION','RELATION_ENDPOINT_REBIND')),
 review_decision varchar(12) NOT NULL DEFAULT 'PENDING'
   CHECK(review_decision IN ('PENDING','APPROVED','REJECTED')),
 status varchar(12) NOT NULL DEFAULT 'PENDING'
   CHECK(status IN ('PENDING','APPROVED','REJECTED','BLOCKED','CONFLICT','APPLIED')),
 target_entity_id uuid,
 temp_entity_id uuid,
 label text,
 definition text,
 disambiguation text,
 source_ref_id uuid,
 target_ref_id uuid,
 relation_label text,
 relation_category varchar(32) CHECK(relation_category IS NULL OR relation_category IN
   ('OTHER','IS_A','PART_OF','CAUSES','RELATED_TO','SUPPORTS','CONTRADICTS')),
 base_entity_version bigint CHECK(base_entity_version IS NULL OR base_entity_version>0),
 proposed_fields jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(proposed_fields)='object'),
 reviewer_conflict boolean NOT NULL DEFAULT false,
 reviewer_finding jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(reviewer_finding)='object'),
 conflict_reason text,
 applied_entity_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(change_set_id,ordinal),
 CONSTRAINT uq_v1_change_operation_set UNIQUE(change_set_id,id),
 FOREIGN KEY(graph_id,change_set_id) REFERENCES v1_graph_change_set(graph_id,id)
);
CREATE INDEX idx_v1_change_operation_state ON v1_change_operation(change_set_id,status,ordinal);
CREATE INDEX idx_v1_change_operation_target ON v1_change_operation(graph_id,target_entity_id);
CREATE INDEX idx_v1_change_operation_temp ON v1_change_operation(change_set_id,temp_entity_id);

CREATE TABLE v1_change_operation_dependency (
 change_set_id uuid NOT NULL,
 operation_id uuid NOT NULL,
 depends_on_operation_id uuid NOT NULL,
 PRIMARY KEY(change_set_id,operation_id,depends_on_operation_id),
 FOREIGN KEY(change_set_id,operation_id) REFERENCES v1_change_operation(change_set_id,id) ON DELETE CASCADE,
 FOREIGN KEY(change_set_id,depends_on_operation_id) REFERENCES v1_change_operation(change_set_id,id) ON DELETE CASCADE,
 CHECK(operation_id<>depends_on_operation_id)
);

CREATE TABLE v1_change_entity_dependency (
 change_set_id uuid NOT NULL,
 operation_id uuid NOT NULL,
 entity_kind varchar(16) NOT NULL CHECK(entity_kind IN ('CONCEPT','RELATION')),
 entity_id uuid NOT NULL,
 expected_entity_version bigint NOT NULL CHECK(expected_entity_version>0),
 read_fields jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(read_fields)='array'),
 base_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(base_snapshot)='object'),
 PRIMARY KEY(change_set_id,operation_id,entity_kind,entity_id),
 FOREIGN KEY(change_set_id,operation_id) REFERENCES v1_change_operation(change_set_id,id) ON DELETE CASCADE
);
CREATE INDEX idx_v1_change_entity_dependency_entity
 ON v1_change_entity_dependency(entity_kind,entity_id,expected_entity_version);

CREATE TABLE v1_change_review_log (
 id uuid PRIMARY KEY,
 change_set_id uuid NOT NULL REFERENCES v1_graph_change_set(id),
 operation_id uuid,
 actor_user_id uuid NOT NULL,
 decision varchar(24) NOT NULL,
 decision_source varchar(24) NOT NULL CHECK(decision_source IN ('USER','DETERMINISTIC','REVIEWER')),
 rationale text,
 structured_result jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(structured_result)='object'),
 created_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(change_set_id,operation_id) REFERENCES v1_change_operation(change_set_id,id)
);
CREATE INDEX idx_v1_change_review_log_set ON v1_change_review_log(change_set_id,created_at);

CREATE TABLE v1_change_apply_request (
 owner_user_id uuid NOT NULL,
 request_id uuid NOT NULL,
 change_set_id uuid NOT NULL REFERENCES v1_graph_change_set(id),
 graph_id uuid NOT NULL REFERENCES v1_graph(id),
 request_fingerprint char(64) NOT NULL,
 status varchar(12) NOT NULL CHECK(status IN ('APPLIED')),
 result_revision bigint NOT NULL,
 result_payload jsonb NOT NULL CHECK(jsonb_typeof(result_payload)='object'),
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_user_id,request_id),
 UNIQUE(graph_id,request_id)
);

CREATE TABLE v1_change_audit_batch (
 id uuid PRIMARY KEY,
 change_set_id uuid NOT NULL REFERENCES v1_graph_change_set(id),
 graph_id uuid NOT NULL REFERENCES v1_graph(id),
 owner_user_id uuid NOT NULL,
 apply_request_id uuid NOT NULL,
 knowledge_revision_before bigint NOT NULL,
 knowledge_revision_after bigint NOT NULL,
 applied_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(owner_user_id,apply_request_id) REFERENCES v1_change_apply_request(owner_user_id,request_id)
);
CREATE INDEX idx_v1_change_audit_graph ON v1_change_audit_batch(graph_id,knowledge_revision_after);

CREATE TABLE v1_change_audit_item (
 id uuid PRIMARY KEY,
 audit_batch_id uuid NOT NULL REFERENCES v1_change_audit_batch(id) ON DELETE CASCADE,
 operation_id uuid NOT NULL REFERENCES v1_change_operation(id),
 operation_type varchar(32) NOT NULL,
 entity_id uuid,
 before_state jsonb NOT NULL CHECK(jsonb_typeof(before_state)='object'),
 after_state jsonb NOT NULL CHECK(jsonb_typeof(after_state)='object'),
 UNIQUE(audit_batch_id,operation_id)
);
