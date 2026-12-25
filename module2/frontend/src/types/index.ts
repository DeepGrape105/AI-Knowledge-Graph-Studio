import type { Node, Edge } from 'reactflow';

export interface GraphData {
  nodes: Node[];
  edges: Edge[];
}

export interface HistoryState {
  nodes: Node[];
  edges: Edge[];
  collapseState?: CollapsedNodeData[];
}

export interface GraphItem {
  id: string;
  title: string;
  createdAt: string;
}

export type LayoutDirection = 'TB' | 'LR';

export interface ReconnectingEdge {
  id: string;
  end: 'source' | 'target';
}

export interface CachedBackupData {
  nodes: Node[];
  edges: Edge[];
  timestamp: number;
}

// 折叠状态：记录被折叠节点及其子树的原始信息
export interface CollapsedNodeData {
  collapsedNodeId: string;
  // 被隐藏的子节点ID列表
  hiddenNodeIds: string[];
  // 被隐藏的边ID列表
  hiddenEdgeIds: string[];
  // 子节点和边的原始数据（用于恢复）
  subtreeNodes: Node[];
  subtreeEdges: Edge[];
}

// 折叠状态存储
export type CollapseState = Map<string, CollapsedNodeData>;

// ========== 节点详情面板相关类型 ==========

/** AI 知识摘要单条记录 */
export interface AISummaryItem {
  id: string;
  angle?: string; // 摘要角度，如"定义与本质"、"核心原理"等
  content: string; // 长文概念解释
  url?: string; // 对应外部链接
  urlTitle?: string; // 链接显示标题
}

/** 节点详情数据结构 */
export interface NodeDetailData {
  nodeId: string;
  nodeName: string;
  path: string; // 面包屑路径，如 "王者荣耀 > 游戏类型 > MOBA > 皮肤"
  summaries: AISummaryItem[];
  note: string; // 用户个人笔记
}

/** 笔记保存请求 */
export interface SaveNoteRequest {
  nodeId: string;
  note: string;
}

/** 笔记保存响应 */
export interface SaveNoteResponse {
  success: boolean;
  nodeId: string;
}

/** 节点详情加载状态 */
export type NodeDetailLoadingState = 'idle' | 'loading' | 'success' | 'error';

declare global {
  interface Window {
    __rfConnecting: boolean;
  }
}
