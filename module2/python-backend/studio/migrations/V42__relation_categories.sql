-- Expand the vocabulary without rewriting existing graph or review rows.
ALTER TABLE v1_relation DROP CONSTRAINT v1_relation_category_check,
    ADD CONSTRAINT v1_relation_category_check CHECK (category IN ('OTHER','IS_A','HAS_SUBTYPE','PART_OF','HAS_PART','CAUSES','DEPENDS_ON','USES','APPLIED_TO','PRODUCES','TRANSFORMS_INTO','HAS_PROPERTY','INFLUENCES','RELATED_TO','SUPPORTS','CONTRADICTS'));
ALTER TABLE v1_change_operation DROP CONSTRAINT v1_change_operation_relation_category_check,
    ADD CONSTRAINT v1_change_operation_relation_category_check CHECK (relation_category IS NULL OR relation_category IN ('OTHER','IS_A','HAS_SUBTYPE','PART_OF','HAS_PART','CAUSES','DEPENDS_ON','USES','APPLIED_TO','PRODUCES','TRANSFORMS_INTO','HAS_PROPERTY','INFLUENCES','RELATED_TO','SUPPORTS','CONTRADICTS'));
