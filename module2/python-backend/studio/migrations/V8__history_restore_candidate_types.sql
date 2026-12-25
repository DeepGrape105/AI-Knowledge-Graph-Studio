ALTER TABLE v1_graph_change_set DROP CONSTRAINT v1_graph_change_set_source_type_check;
ALTER TABLE v1_graph_change_set ADD CONSTRAINT v1_graph_change_set_source_type_check
 CHECK(source_type IN ('FIXTURE','KEYWORD_AGENT','TEXT_AGENT','MANUAL_IMPORT','HISTORY_RESTORE'));
ALTER TABLE v1_change_operation DROP CONSTRAINT v1_change_operation_operation_type_check;
ALTER TABLE v1_change_operation ADD CONSTRAINT v1_change_operation_operation_type_check
 CHECK(operation_type IN ('CREATE_CONCEPT','UPDATE_CONCEPT','DELETE_CONCEPT','RESTORE_CONCEPT',
  'BIND_CONCEPT','CREATE_RELATION','UPDATE_RELATION','DELETE_RELATION','RESTORE_RELATION',
  'RELATION_ENDPOINT_REBIND'));
