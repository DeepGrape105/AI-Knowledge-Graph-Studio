-- Additive V1 schema; Legacy boxes remain authoritative until explicit cutover.
CREATE TABLE IF NOT EXISTS v1_graph (
 id uuid PRIMARY KEY, owner_user_id uuid NOT NULL, creation_request_id uuid NOT NULL, title text NOT NULL,
 box_state varchar(16) NOT NULL CHECK (box_state IN ('DRAFT','BRAINSTORM','RECYCLED')),
 source_box_state varchar(16) CHECK (source_box_state IN ('DRAFT','BRAINSTORM')),
 knowledge_revision bigint NOT NULL DEFAULT 0 CHECK (knowledge_revision >= 0),
 annotation_revision bigint NOT NULL DEFAULT 0 CHECK (annotation_revision >= 0),
 view_revision bigint NOT NULL DEFAULT 0 CHECK (view_revision >= 0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 deleted_at timestamptz,
 CONSTRAINT uq_v1_graph_owner UNIQUE(id,owner_user_id),
 CONSTRAINT uq_v1_graph_create UNIQUE(owner_user_id,creation_request_id),
 CONSTRAINT ck_v1_graph_recycle CHECK ((box_state='RECYCLED')=(deleted_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_v1_graph_owner_box ON v1_graph(owner_user_id,box_state,updated_at DESC);
CREATE TABLE IF NOT EXISTS v1_concept (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id),
 label text NOT NULL CHECK (length(btrim(label))>0), definition text, disambiguation text,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata)='object'),
 entity_version bigint NOT NULL DEFAULT 1 CHECK(entity_version>0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 deleted_at timestamptz, CONSTRAINT uq_v1_concept_graph UNIQUE(graph_id,id)
);
CREATE INDEX IF NOT EXISTS idx_v1_concept_live ON v1_concept(graph_id,id) WHERE deleted_at IS NULL;
CREATE TABLE IF NOT EXISTS v1_concept_alias (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL, concept_id uuid NOT NULL,
 alias text NOT NULL CHECK(length(btrim(alias))>0), normalized_alias text NOT NULL,
 confirmed boolean NOT NULL DEFAULT false,
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id),
 UNIQUE(graph_id,concept_id,normalized_alias)
);
CREATE INDEX IF NOT EXISTS idx_v1_alias_lookup ON v1_concept_alias(graph_id,normalized_alias);
CREATE TABLE IF NOT EXISTS v1_identity_decision (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id), term_key text NOT NULL,
 context_key text NOT NULL, concept_id uuid, confirmed_by uuid NOT NULL,
 decision varchar(12) NOT NULL CHECK(decision IN ('SAME','DIFFERENT','RELATED','UNCERTAIN')),
 decided_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id),
 UNIQUE(graph_id,term_key,context_key)
);
CREATE TABLE IF NOT EXISTS v1_relation (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id),
 source_concept_id uuid NOT NULL, target_concept_id uuid NOT NULL,
 label text NOT NULL DEFAULT '', category varchar(32) NOT NULL DEFAULT 'OTHER'
 CHECK(category IN ('OTHER','IS_A','PART_OF','CAUSES','RELATED_TO','SUPPORTS','CONTRADICTS')),
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(metadata)='object'),
 entity_version bigint NOT NULL DEFAULT 1 CHECK(entity_version>0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 deleted_at timestamptz, CONSTRAINT uq_v1_relation_graph UNIQUE(graph_id,id),
 FOREIGN KEY(graph_id,source_concept_id) REFERENCES v1_concept(graph_id,id),
 FOREIGN KEY(graph_id,target_concept_id) REFERENCES v1_concept(graph_id,id)
);
CREATE INDEX IF NOT EXISTS idx_v1_relation_source ON v1_relation(graph_id,source_concept_id) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_v1_relation_target ON v1_relation(graph_id,target_concept_id) WHERE deleted_at IS NULL;
CREATE TABLE IF NOT EXISTS v1_graph_view (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id),
 is_default boolean NOT NULL DEFAULT false, layout_direction varchar(2) NOT NULL DEFAULT 'LR'
 CHECK(layout_direction IN ('LR','TB')),
 collapsed_concept_ids jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(collapsed_concept_ids)='array'),
 filter_spec jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(filter_spec)='object'),
 created_at timestamptz NOT NULL DEFAULT now(),
 CONSTRAINT uq_v1_view_graph UNIQUE(graph_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_v1_default_view ON v1_graph_view(graph_id) WHERE is_default;
CREATE TABLE IF NOT EXISTS v1_concept_position (
 graph_id uuid NOT NULL, view_id uuid NOT NULL, concept_id uuid NOT NULL,
 x double precision NOT NULL CHECK(x NOT IN ('Infinity'::float8,'-Infinity'::float8,'NaN'::float8)),
 y double precision NOT NULL CHECK(y NOT IN ('Infinity'::float8,'-Infinity'::float8,'NaN'::float8)),
 manually_positioned boolean NOT NULL DEFAULT false,
 style_override jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(style_override)='object'),
 PRIMARY KEY(graph_id,view_id,concept_id),
 FOREIGN KEY(graph_id,view_id) REFERENCES v1_graph_view(graph_id,id),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id)
);
CREATE INDEX IF NOT EXISTS idx_v1_position_concept ON v1_concept_position(graph_id,concept_id);
CREATE TABLE IF NOT EXISTS v1_relation_view (
 graph_id uuid NOT NULL, view_id uuid NOT NULL, relation_id uuid NOT NULL,
 source_handle text, target_handle text,
 style_override jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(style_override)='object'),
 PRIMARY KEY(graph_id,view_id,relation_id),
 FOREIGN KEY(graph_id,view_id) REFERENCES v1_graph_view(graph_id,id),
 FOREIGN KEY(graph_id,relation_id) REFERENCES v1_relation(graph_id,id)
);
CREATE INDEX IF NOT EXISTS idx_v1_relation_view_relation ON v1_relation_view(graph_id,relation_id);
CREATE TABLE IF NOT EXISTS v1_annotation (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL, concept_id uuid NOT NULL,
 owner_user_id uuid NOT NULL, content text NOT NULL,
 note_revision bigint NOT NULL DEFAULT 1 CHECK(note_revision>0),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
 deleted_at timestamptz,
 FOREIGN KEY(graph_id,owner_user_id) REFERENCES v1_graph(id,owner_user_id),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id),
 UNIQUE(graph_id,concept_id,owner_user_id),
 CONSTRAINT uq_v1_annotation_graph_owner UNIQUE(graph_id,id,owner_user_id)
);
CREATE INDEX IF NOT EXISTS idx_v1_annotation_live ON v1_annotation(graph_id,concept_id) WHERE deleted_at IS NULL;
-- Source/evidence identity skeleton only; no automatic evidence claims in this batch.
CREATE TABLE IF NOT EXISTS v1_source_document (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id),
 source_kind varchar(32) NOT NULL, source_ref text,
 metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
 CONSTRAINT uq_v1_source_graph UNIQUE(graph_id,id)
);
CREATE TABLE IF NOT EXISTS v1_evidence (
 id uuid PRIMARY KEY, graph_id uuid NOT NULL REFERENCES v1_graph(id),
 source_id uuid NOT NULL, concept_id uuid, relation_id uuid,
 locator text, excerpt text, verification_status varchar(24) NOT NULL DEFAULT 'UNVERIFIED',
 FOREIGN KEY(graph_id,source_id) REFERENCES v1_source_document(graph_id,id),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id),
 FOREIGN KEY(graph_id,relation_id) REFERENCES v1_relation(graph_id,id),
 CHECK((concept_id IS NOT NULL)<>(relation_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_v1_evidence_source ON v1_evidence(graph_id,source_id);
CREATE INDEX IF NOT EXISTS idx_v1_evidence_concept ON v1_evidence(graph_id,concept_id);
CREATE INDEX IF NOT EXISTS idx_v1_evidence_relation ON v1_evidence(graph_id,relation_id);
-- Source table is part of Legacy identity. No data is copied in batch 1.
CREATE TABLE IF NOT EXISTS v1_legacy_graph_map (
 owner_user_id uuid NOT NULL, source_table varchar(32) NOT NULL
 CHECK(source_table IN ('brainstorm_box','draft_box','recycle_box')),
 legacy_graph_id text NOT NULL, graph_id uuid NOT NULL UNIQUE REFERENCES v1_graph(id),
 original_graph_json jsonb,
 PRIMARY KEY(owner_user_id,source_table,legacy_graph_id),
 CONSTRAINT uq_v1_legacy_graph_target UNIQUE(owner_user_id,source_table,legacy_graph_id,graph_id)
);
CREATE TABLE IF NOT EXISTS v1_legacy_entity_map (
 owner_user_id uuid NOT NULL, source_table varchar(32) NOT NULL,
 legacy_graph_id text NOT NULL, entity_kind varchar(16) NOT NULL
 CHECK(entity_kind IN ('CONCEPT','RELATION')),
 legacy_local_id text NOT NULL, legacy_ordinal integer NOT NULL CHECK(legacy_ordinal>=0),
 graph_id uuid NOT NULL, concept_id uuid, relation_id uuid, original_payload jsonb NOT NULL,
 PRIMARY KEY(owner_user_id,source_table,legacy_graph_id,entity_kind,legacy_ordinal),
 UNIQUE(owner_user_id,source_table,legacy_graph_id,entity_kind,legacy_local_id),
 CHECK ((entity_kind='CONCEPT' AND concept_id IS NOT NULL AND relation_id IS NULL)
     OR (entity_kind='RELATION' AND relation_id IS NOT NULL AND concept_id IS NULL)),
 FOREIGN KEY(owner_user_id,source_table,legacy_graph_id,graph_id)
 REFERENCES v1_legacy_graph_map(owner_user_id,source_table,legacy_graph_id,graph_id),
 FOREIGN KEY(graph_id,concept_id) REFERENCES v1_concept(graph_id,id),
 FOREIGN KEY(graph_id,relation_id) REFERENCES v1_relation(graph_id,id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_v1_legacy_concept_target ON v1_legacy_entity_map(concept_id) WHERE concept_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_v1_legacy_relation_target ON v1_legacy_entity_map(relation_id) WHERE relation_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS v1_legacy_note_map (
 owner_user_id uuid NOT NULL, source_table varchar(32) NOT NULL, legacy_graph_id text NOT NULL,
 legacy_note_id text NOT NULL, graph_id uuid NOT NULL, annotation_id uuid NOT NULL UNIQUE,
 original_payload jsonb NOT NULL,
 PRIMARY KEY(owner_user_id,source_table,legacy_graph_id,legacy_note_id),
 FOREIGN KEY(owner_user_id,source_table,legacy_graph_id,graph_id)
 REFERENCES v1_legacy_graph_map(owner_user_id,source_table,legacy_graph_id,graph_id),
 FOREIGN KEY(graph_id,annotation_id,owner_user_id)
 REFERENCES v1_annotation(graph_id,id,owner_user_id)
);
CREATE TABLE IF NOT EXISTS v1_legacy_migration_status (
 owner_user_id uuid NOT NULL, source_table varchar(32) NOT NULL, legacy_graph_id text NOT NULL,
 state varchar(20) NOT NULL CHECK(state IN ('SCANNED','BLOCKED','COPIED','VERIFIED','CUT_OVER')),
 source_sha256 char(64), anomaly_report jsonb NOT NULL DEFAULT '[]'::jsonb,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_user_id,source_table,legacy_graph_id),
 FOREIGN KEY(owner_user_id,source_table,legacy_graph_id)
 REFERENCES v1_legacy_graph_map(owner_user_id,source_table,legacy_graph_id)
);
CREATE TABLE IF NOT EXISTS v1_orphan_note_archive (
 id uuid PRIMARY KEY, owner_user_id uuid NOT NULL,
 source_table varchar(32) NOT NULL CHECK(source_table IN ('brainstorm_box','draft_box','recycle_box')),
 legacy_graph_id text NOT NULL, legacy_node_id text NOT NULL, legacy_note_id text NOT NULL,
 content text NOT NULL, reason text NOT NULL, archived_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(owner_user_id,source_table,legacy_graph_id,legacy_note_id),
 FOREIGN KEY(owner_user_id,source_table,legacy_graph_id)
 REFERENCES v1_legacy_graph_map(owner_user_id,source_table,legacy_graph_id)
);
CREATE INDEX IF NOT EXISTS idx_v1_orphan_scope ON v1_orphan_note_archive(owner_user_id,source_table,legacy_graph_id);
