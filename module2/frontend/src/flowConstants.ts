import type { EdgeTypes, NodeTypes } from 'reactflow';
import { CustomNode } from './components/CustomNode';
import { CustomEdge } from './components/CustomEdge';

export const nodeTypes = { custom: CustomNode } satisfies NodeTypes;
export const edgeTypes = { custom: CustomEdge } satisfies EdgeTypes;

export const STORAGE_KEY = 'knowledge-graph-backup';
export const DEFAULT_GRAPH_NAME = '未命名';
