import dagre from 'dagre';
import type { Node, Edge } from 'reactflow';
import type { LayoutDirection, CollapsedNodeData } from '../types';
import { descendantIds, movableDescendantIds } from './legacySafety';

// ============ 常量 ============
const NODE_MIN_WIDTH = 110;
const NODE_MAX_WIDTH = 220;
const NODE_HEIGHT = 60;
const CHAR_WIDTH = 11;
const CHAR_PADDING = 30;

const SPACING = {
  LR: { rankSep: 150, nodeSep: 50 },
  TB: { rankSep: 80, nodeSep: 50 },
};

const GAP = {
  col: 120,       // 列间距
  row: 10,        // 子节点行间距
  subtree: 30,    // 子树间距
};

// ============ 工具函数 ============
function getNodeWidth(label: string): number {
  return Math.min(NODE_MAX_WIDTH, Math.max(NODE_MIN_WIDTH, label.length * CHAR_WIDTH + CHAR_PADDING));
}

interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
  id: string; // 根节点ID
}

// 计算节点边界
function nodeToRect(node: Node): Rect {
  return {
    x: node.position.x,
    y: node.position.y,
    w: getNodeWidth(node.data.label as string),
    h: NODE_HEIGHT,
    id: node.id,
  };
}

// 合并两个矩形
function mergeRects(a: Rect, b: Rect): Rect {
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    w: Math.max(a.x + a.w, b.x + b.w) - Math.min(a.x, b.x),
    h: Math.max(a.y + a.h, b.y + b.h) - Math.min(a.y, b.y),
    id: a.id,
  };
}

// 计算节点及其所有子孙的边界
function getSubtreeBounds(nodeId: string, nodes: Node[], edges: Edge[]): Rect | null {
  const root = nodes.find(n => n.id === nodeId);
  if (!root) return null;

  let rect = nodeToRect(root);

  const visited = new Set([nodeId]);
  function expand(id: string) {
    const children = edges.filter(e => e.source === id).map(e => e.target);
    for (const childId of children) {
      if (visited.has(childId)) continue;
      visited.add(childId);
      const child = nodes.find(n => n.id === childId);
      if (child) {
        rect = mergeRects(rect, nodeToRect(child));
        expand(childId);
      }
    }
  }

  expand(nodeId);
  return rect;
}

// 移动整个子树
function shiftSubtree(nodeId: string, nodes: Node[], edges: Edge[], dx: number, dy: number): Node[] {
  const movable = new Set([nodeId, ...movableDescendantIds(nodeId, edges)]);
  return nodes.map(n => movable.has(n.id)
    ? { ...n, position: { x: n.position.x + dx, y: n.position.y + dy } }
    : n);
}

// 获取根祖先（环图中回到首次访问的节点）
function getRootAncestor(nodeId: string, edges: Edge[]): string {
  const visited = new Set<string>();
  let current = nodeId;
  while (!visited.has(current)) {
    visited.add(current);
    const parent = edges.find(e => e.target === current)?.source;
    if (!parent) return current;
    current = parent;
  }
  return current;
}

// ============ 核心布局算法 ============

export const getIncrementalLayoutedElements = (
  existingNodes: Node[],
  existingEdges: Edge[],
  newNodes: Node[],
  newEdges: Edge[],
  direction: LayoutDirection = 'LR',
  parentNodeId?: string
): { nodes: Node[]; edges: Edge[] } => {
  if (existingNodes.length === 0) {
    return getLayoutedElements([...newNodes], [...newEdges], direction);
  }

  // 1. 复制现有节点
  let resultNodes = existingNodes.map(n => ({ ...n }));
  const allEdges = [...existingEdges, ...newEdges];

  const parent = parentNodeId ? resultNodes.find(n => n.id === parentNodeId) : null;
  const parentWidth = parent ? getNodeWidth(parent.data.label as string) : NODE_MIN_WIDTH;

  // 2. 放置新子节点（紧密排列）
  const positionedNewNodes: Node[] = newNodes.map((node, index) => {
    let x: number;
    let y: number;

    if (parent) {
      if (direction === 'LR') {
        x = parent.position.x + parentWidth + GAP.col;
        y = parent.position.y + (index - (newNodes.length - 1) / 2) * (NODE_HEIGHT + GAP.row);
      } else {
        y = parent.position.y + NODE_HEIGHT + GAP.col;
        x = parent.position.x + (index - (newNodes.length - 1) / 2) * (NODE_HEIGHT + GAP.row);
      }
    } else {
      const rightmost = resultNodes.reduce((max, n) =>
        Math.max(max, n.position.x + getNodeWidth(n.data.label as string)), 0
      );
      x = rightmost + GAP.col;
      y = 50 + index * (NODE_HEIGHT + GAP.row);
    }

    return { ...node, position: { x, y } };
  });

  // 合并所有节点
  let allNodes = [...resultNodes, ...positionedNewNodes];

  // 3. 找出所有顶层根节点
  const allTargets = new Set(allEdges.map(e => e.target));
  const rootIds = allNodes.filter(n => !allTargets.has(n.id)).map(n => n.id);

  // 4. 迭代解决所有子树的冲突
  for (let iter = 0; iter < 100; iter++) {
    let changed = false;

    // 计算所有根节点的子树边界
    const subtrees: Rect[] = [];
    for (const rootId of rootIds) {
      const bounds = getSubtreeBounds(rootId, allNodes, allEdges);
      if (bounds) subtrees.push(bounds);
    }

    // 按Y坐标排序
    subtrees.sort((a, b) => a.y - b.y);

    // 检测相邻子树的冲突
    for (let i = 0; i < subtrees.length - 1; i++) {
      const curr = subtrees[i];
      const next = subtrees[i + 1];

      // 检测Y轴重叠
      const yOverlap = !(curr.y + curr.h + GAP.subtree < next.y ||
                         next.y + next.h + GAP.subtree < curr.y);

      // 检测X轴重叠（同一列）
      const currCenterX = curr.x + curr.w / 2;
      const nextCenterX = next.x + next.w / 2;
      const xOverlap = Math.abs(currCenterX - nextCenterX) < GAP.col * 0.7;

      if (yOverlap && xOverlap) {
        // 下方子树需要下推
        const pushAmount = (curr.y + curr.h + GAP.subtree) - next.y;

        if (pushAmount > 0) {
          allNodes = shiftSubtree(next.id, allNodes, allEdges, 0, pushAmount);
          next.y += pushAmount; // 更新内存中的边界
          changed = true;
        }
      }
    }

    // 同时检测新子节点与其他子树的冲突
    if (positionedNewNodes.length > 0) {
      // 计算新子节点的边界
      let newBounds: Rect | null = null;
      for (const node of positionedNewNodes) {
        const rect = nodeToRect(node);
        newBounds = newBounds ? mergeRects(newBounds, rect) : rect;
      }

      if (newBounds) {
        for (const subtree of subtrees) {
          // 跳过新子节点自身所属的子树
          if (positionedNewNodes.some(n => getRootAncestor(n.id, allEdges) === subtree.id)) continue;

          const yOverlap = !(newBounds.y + newBounds.h + GAP.subtree < subtree.y ||
                             subtree.y + subtree.h + GAP.subtree < newBounds.y);

          const newCenterX = newBounds.x + newBounds.w / 2;
          const subCenterX = subtree.x + subtree.w / 2;
          const xOverlap = Math.abs(newCenterX - subCenterX) < GAP.col * 0.7;

          if (yOverlap && xOverlap) {
            const pushAmount = (newBounds.y + newBounds.h + GAP.subtree) - subtree.y;

            if (pushAmount > 0) {
              allNodes = shiftSubtree(subtree.id, allNodes, allEdges, 0, pushAmount);
              subtree.y += pushAmount;
              changed = true;
            }
          }
        }
      }
    }

    if (!changed) break;
  }

  return {
    nodes: allNodes,
    edges: allEdges,
  };
};

// ============ 完整布局（Dagre） ============

export const getLayoutedElements = (
  nodes: Node[],
  edges: Edge[],
  direction: LayoutDirection = 'LR'
) => {
  if (nodes.length === 0) return { nodes: [], edges };

  const cfg = SPACING[direction];
  const nodeSep = nodes.length > 20 ? 40 : nodes.length > 10 ? 45 : 50;

  const dagreGraph = new dagre.graphlib.Graph();
  dagreGraph.setDefaultEdgeLabel(() => ({}));

  edges.forEach(edge => dagreGraph.setEdge(edge.source, edge.target, { directed: false }));

  dagreGraph.setGraph({
    rankdir: direction,
    nodesep: nodeSep,
    ranksep: cfg.rankSep,
    marginx: 40,
    marginy: 40,
    ranker: 'network-simplex'
  });

  nodes.forEach(node => {
    dagreGraph.setNode(node.id, { width: getNodeWidth(node.data.label as string), height: NODE_HEIGHT });
  });

  dagre.layout(dagreGraph);

  const layoutedNodes = nodes.map(node => {
    const pos = dagreGraph.node(node.id);
    const width = getNodeWidth(node.data.label as string);
    return { ...node, position: { x: pos.x - width / 2, y: pos.y - NODE_HEIGHT / 2 } };
  });

  return { nodes: layoutedNodes, edges };
};

// ============ 文本分析增量布局 ============

/**
 * 文本分析专用增量布局
 * 保留现有节点位置，新增节点智能放置
 * 智能匹配新文本中的关键词与现有节点
 */
export const getTextAnalysisIncrementalLayout = (
  existingNodes: Node[],
  existingEdges: Edge[],
  newNodes: Node[],
  newEdges: Edge[],
  direction: LayoutDirection = 'LR'
): { nodes: Node[]; edges: Edge[] } => {
  // 如果没有现有节点，使用标准布局
  if (existingNodes.length === 0) {
    return getLayoutedElements([...newNodes], [...newEdges], direction);
  }

  // 1. 构建 label -> nodeId 的完整映射（包括现有节点和新节点）
  const labelToNodeId = new Map<string, string>();
  const nodeIdToLabel = new Map<string, string>();

  // 现有节点
  existingNodes.forEach(n => {
    const label = n.data.label as string;
    labelToNodeId.set(label, n.id);
    nodeIdToLabel.set(n.id, label);
  });

  // 新节点（尚未放置的）
  newNodes.forEach(n => {
    const label = n.data.label as string;
    if (!labelToNodeId.has(label)) {
      labelToNodeId.set(label, n.id);
    }
    nodeIdToLabel.set(n.id, label);
  });

  // 2. 区分真正的新节点（不存在于现有图谱中）和匹配到的节点
  const trulyNewNodes: Node[] = [];
  const matchedLabels = new Set<string>();

  for (const newNode of newNodes) {
    const label = newNode.data.label as string;
    const existsInGraph = existingNodes.some(n => n.data.label === label);
    
    if (existsInGraph) {
      matchedLabels.add(label);
    } else {
      trulyNewNodes.push(newNode);
    }
  }

  // 3. 计算新节点的放置位置
  const placedNewNodes: Node[] = [];
  
  if (trulyNewNodes.length > 0) {
    // 找到现有节点中最右侧的边界
    const rightmost = existingNodes.reduce((max, n) => {
      const width = getNodeWidth(n.data.label as string);
      return Math.max(max, n.position.x + width);
    }, 0);

    // 计算现有节点中最右侧那一列
    const rightColumnNodes = existingNodes.filter(n => {
      const width = getNodeWidth(n.data.label as string);
      return Math.abs((n.position.x + width) - rightmost) < GAP.col * 0.8;
    });

    // 计算新节点的起始位置
    let startX = rightmost + GAP.col;
    let startY: number;

    if (rightColumnNodes.length > 0) {
      const bottomNode = rightColumnNodes.reduce((max, n) => 
        n.position.y > max.position.y ? n : max
      );
      startY = bottomNode.position.y + NODE_HEIGHT + GAP.row;
    } else {
      const allY = existingNodes.map(n => n.position.y);
      const minY = Math.min(...allY);
      const maxY = Math.max(...allY);
      startY = (minY + maxY) / 2;
    }

    // 放置新节点（垂直排列）
    trulyNewNodes.forEach((node, index) => {
      placedNewNodes.push({
        ...node,
        position: {
          x: startX,
          y: startY + index * (NODE_HEIGHT + GAP.row)
        }
      });
      // 更新映射
      labelToNodeId.set(node.data.label as string, node.id);
    });
  }

  // 4. 合并所有节点
  let resultNodes = [...existingNodes.map(n => ({ ...n })), ...placedNewNodes];

  // 5. 构建完整的边列表
  const allEdges = [...existingEdges];
  
  for (const edge of newEdges) {
    // 获取源和目标节点的 label
    const sourceId = edge.source as string;
    const targetId = edge.target as string;
    
    const sourceLabel = nodeIdToLabel.get(sourceId) || sourceId;
    const targetLabel = nodeIdToLabel.get(targetId) || targetId;

    // 查找或使用节点 ID
    let finalSourceId = labelToNodeId.get(sourceLabel) || sourceId;
    let finalTargetId = labelToNodeId.get(targetLabel) || targetId;

    // 如果源节点是真正的新节点但不在 placedNewNodes 中，跳过这条边
    // （因为这个节点不存在于 resultNodes 中）
    const sourceExists = resultNodes.some(n => n.id === finalSourceId);
    const targetExists = resultNodes.some(n => n.id === finalTargetId);
    
    if (!sourceExists || !targetExists) {
      continue;
    }

    // 检查边是否已存在（完全相同的 source, target, label）
    const edgeExists = allEdges.some(e => 
      e.source === finalSourceId && 
      e.target === finalTargetId && 
      e.data?.label === edge.data?.label
    );

    if (!edgeExists) {
      allEdges.push({
        ...edge,
        id: edge.id || `edge_${Date.now()}_${Math.random().toString(36).substr(2, 9)}`,
        source: finalSourceId,
        target: finalTargetId,
      });
    }
  }

  // 6. 解决新节点与现有节点的冲突
  if (placedNewNodes.length > 0) {
    const allTargets = new Set(allEdges.map(e => e.target));
    const rootIds = resultNodes.filter(n => !allTargets.has(n.id)).map(n => n.id);

    for (let iter = 0; iter < 100; iter++) {
      let changed = false;

      const subtrees: Rect[] = [];
      for (const rootId of rootIds) {
        const bounds = getSubtreeBounds(rootId, resultNodes, allEdges);
        if (bounds) subtrees.push(bounds);
      }

      // 计算新节点的边界
      let newBounds: Rect | null = null;
      for (const node of placedNewNodes) {
        const rect = nodeToRect(node);
        newBounds = newBounds ? mergeRects(newBounds, rect) : rect;
      }

      if (!newBounds) break;

      // 检测新节点与其他子树的冲突
      for (const subtree of subtrees) {
        if (placedNewNodes.some(n => getRootAncestor(n.id, allEdges) === subtree.id)) continue;

        const yOverlap = !(newBounds.y + newBounds.h + GAP.subtree < subtree.y ||
                           subtree.y + subtree.h + GAP.subtree < newBounds.y);

        const newCenterX = newBounds.x + newBounds.w / 2;
        const subCenterX = subtree.x + subtree.w / 2;
        const xOverlap = Math.abs(newCenterX - subCenterX) < GAP.col * 0.7;

        if (yOverlap && xOverlap) {
          const pushAmount = (newBounds.y + newBounds.h + GAP.subtree) - subtree.y;

          if (pushAmount > 0) {
            const shifted = shiftSubtree(subtree.id, resultNodes, allEdges, 0, pushAmount);
            resultNodes = shifted;
            subtree.y += pushAmount;
            changed = true;
          }
        }
      }

      if (!changed) break;
    }
  }

  return {
    nodes: resultNodes,
    edges: allEdges,
  };
};

// ============ 辅助函数 ============

export const getClosestHandle = (
  mouseX: number, mouseY: number,
  nodeX: number, nodeY: number,
  nodeWidth: number, nodeHeight: number
): string | null => {
  const handles = [
    { id: 'top', x: nodeX + nodeWidth / 2, y: nodeY },
    { id: 'bottom', x: nodeX + nodeWidth / 2, y: nodeY + nodeHeight },
    { id: 'left', x: nodeX, y: nodeY + nodeHeight / 2 },
    { id: 'right', x: nodeX + nodeWidth, y: nodeY + nodeHeight / 2 },
  ];

  let closest = null;
  let minDist = Infinity;
  for (const h of handles) {
    const d = Math.sqrt((mouseX - h.x) ** 2 + (mouseY - h.y) ** 2);
    if (d < minDist) { minDist = d; closest = h.id; }
  }
  return closest;
};

export const fixEdgeAnchors = (edges: Edge[], layoutDirection: LayoutDirection) => {
  return edges.map(edge => ({
    ...edge,
    sourceHandle: edge.sourceHandle || (layoutDirection === 'LR' ? 'right' : 'bottom'),
    targetHandle: edge.targetHandle || (layoutDirection === 'LR' ? 'left' : 'top'),
  }));
};

// ============ 折叠/展开功能 ============

// 获取节点的所有子孙节点ID（仅第一层子节点，不包括已折叠的子树）
export function getDirectChildren(nodeId: string, edges: Edge[]): string[] {
  return edges.filter(e => e.source === nodeId).map(e => e.target);
}

// 获取节点的所有子孙节点ID（递归）
export function getDescendantIds(nodeId: string, edges: Edge[]): string[] {
  return descendantIds(nodeId, edges);
}

// 折叠节点：隐藏其直接子节点的子树（如果子节点本身已折叠，则跳过）
export function collapseNode(
  nodeId: string,
  nodes: Node[],
  edges: Edge[],
  collapseState: CollapsedNodeData[]
): { nodes: Node[]; edges: Edge[]; collapseState: CollapsedNodeData[] } {
  if (!nodes.some(n => n.id === nodeId) || collapseState.some(c => c.collapsedNodeId === nodeId)) {
    return { nodes, edges, collapseState };
  }
  const descendants = new Set(descendantIds(nodeId, edges));
  // An edge back to the parent makes tree-style collapse ambiguous. Keep the graph visible.
  if (edges.some(e => descendants.has(e.source) && e.target === nodeId)) {
    return { nodes, edges, collapseState };
  }
  // A node reachable from outside this subtree remains visible, along with its descendants.
  const shared = new Set<string>();
  const queue = [...descendants].filter(id => edges.some(e => e.target === id && e.source !== nodeId && !descendants.has(e.source)));
  while (queue.length) {
    const id = queue.shift()!;
    if (shared.has(id)) continue;
    shared.add(id);
    for (const edge of edges) if (edge.source === id && descendants.has(edge.target)) queue.push(edge.target);
  }
  const hiddenNodeIds = [...descendants].filter(id => !shared.has(id));
  if (!hiddenNodeIds.length) return { nodes, edges, collapseState };
  const hidden = new Set(hiddenNodeIds);
  const hiddenEdgeIds = edges.filter(e => hidden.has(e.source) || hidden.has(e.target)).map(e => e.id);
  const nextState = [...collapseState, {
    collapsedNodeId: nodeId, hiddenNodeIds, hiddenEdgeIds,
    subtreeNodes: nodes.filter(n => hidden.has(n.id)),
    subtreeEdges: edges.filter(e => hiddenEdgeIds.includes(e.id)),
  }];
  return applyCollapseVisibility(nodes, edges, nextState);
}

function applyCollapseVisibility(nodes: Node[], edges: Edge[], collapseState: CollapsedNodeData[]) {
  const hiddenNodes = new Set(collapseState.flatMap(c => c.hiddenNodeIds));
  const hiddenEdges = new Set(collapseState.flatMap(c => c.hiddenEdgeIds));
  const counts = new Map(collapseState.map(c => [c.collapsedNodeId, c.hiddenNodeIds.length]));
  return {
    nodes: nodes.map(n => ({ ...n, hidden: hiddenNodes.has(n.id), data: {
      ...n.data, collapsed: counts.has(n.id), childCount: counts.get(n.id),
    } })),
    edges: edges.map(e => ({ ...e, hidden: hiddenEdges.has(e.id) || hiddenNodes.has(e.source) || hiddenNodes.has(e.target) })),
    collapseState,
  };
}

// 展开节点：恢复子树，保持原有位置
export function expandNode(
  nodeId: string,
  nodes: Node[],
  edges: Edge[],
  collapseState: CollapsedNodeData[]
): { nodes: Node[]; edges: Edge[]; collapseState: CollapsedNodeData[] } {
  return applyCollapseVisibility(nodes, edges, collapseState.filter(c => c.collapsedNodeId !== nodeId));
}

// 展开所有嵌套的折叠节点（递归恢复）
export function expandAll(
  nodes: Node[],
  edges: Edge[],
  collapseState: CollapsedNodeData[]
): { nodes: Node[]; edges: Edge[]; collapseState: CollapsedNodeData[] } {
  let currentNodes = nodes;
  let currentEdges = edges;
  let currentCollapseState = [...collapseState];

  // 递归展开直到没有折叠节点
  while (currentCollapseState.length > 0) {
    // 找到没有父节点在折叠状态中的折叠节点
    let expandedAny = false;

    for (const collapse of [...currentCollapseState]) {
      // 检查父节点是否也被折叠
      const parentCollapsed = currentCollapseState.find(c =>
        c.collapsedNodeId !== collapse.collapsedNodeId &&
        c.hiddenNodeIds.includes(collapse.collapsedNodeId)
      );

      if (!parentCollapsed) {
        // 父节点没有被折叠，可以安全展开
        const result = expandNode(collapse.collapsedNodeId, currentNodes, currentEdges, currentCollapseState);
        currentNodes = result.nodes;
        currentEdges = result.edges;
        currentCollapseState = result.collapseState;
        expandedAny = true;
      }
    }

    if (!expandedAny) break;
  }

  return {
    nodes: currentNodes,
    edges: currentEdges,
    collapseState: currentCollapseState,
  };
}
