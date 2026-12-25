ALTER TABLE studio_tool_observation DROP CONSTRAINT studio_tool_observation_tool_check;
ALTER TABLE studio_tool_observation ADD CONSTRAINT studio_tool_observation_tool_check
 CHECK (tool IN ('search_graph', 'graph_neighbors', 'read_document', 'read_task_context'));
