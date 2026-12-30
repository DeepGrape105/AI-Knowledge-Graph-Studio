import { privateStorageKey } from '../utils/privateStorage';
import { useEffect, useMemo, useLayoutEffect, useRef } from 'react';
import ReactFlow, { Background, Controls, ReactFlowProvider, useNodesInitialized, useReactFlow, useStore,
  type Edge, type Node } from 'reactflow';
import { Maximize2, Minimize2, Network, PanelLeftClose } from 'lucide-react';
import { edgeTypes, nodeTypes } from '../flowConstants';

export interface ChatGraphData { nodes: Node[]; edges: Edge[] }

function FitGraph({ layout, focus, graphId, holding, expanded }: {
  layout:string; focus:number; graphId:string; holding:boolean; expanded:boolean;
}) {
  const previousFocus = useRef(focus);
  const cameraKey = privateStorageKey('review-viewport-' + graphId);
  const { getViewport, setViewport } = useReactFlow();
  const ready = useNodesInitialized();
  const width = useStore(state => state.width);
  const height = useStore(state => state.height);
  const { fitView, getNodes, getEdges } = useReactFlow();
  // Freeze the actual camera before the review column closes, including manual pan/zoom.
  const captured = useRef(false);
  useLayoutEffect(() => {
    if (!holding) { captured.current = false; return; }
    if (captured.current || !ready) return;
    captured.current = true;
    try {
      sessionStorage.setItem(cameraKey,JSON.stringify({layout,expanded,width,height,view:getViewport()}));
    } catch { /* Storage limits must not interrupt submission. */ }
  },[holding,ready,cameraKey,layout,expanded,width,height,getViewport]);
  useEffect(() => {
    if (!ready || !width || !height || holding) return;
    const locate = previousFocus.current !== focus;
    previousFocus.current = focus;
    const frame = requestAnimationFrame(() => {
      try {
        const saved = JSON.parse(sessionStorage.getItem(cameraKey) ?? 'null');
        if (locate) sessionStorage.removeItem(cameraKey);
        else if (saved?.layout === layout && saved.expanded === expanded &&
            width >= saved.width && height >= saved.height &&
            [saved.view.x,saved.view.y,saved.view.zoom].every(Number.isFinite) && saved.view.zoom > 0) {
          void setViewport(saved.view);
          return;
        }
      } catch { /* A missing camera can always be fitted to the available space. */ }
      const ids = new Set(getEdges().filter(edge => edge.data?.studioCandidate)
        .flatMap(edge => [edge.source, edge.target]));
      const candidates = getNodes().filter(node => node.data.studioCandidate || ids.has(node.id));
      void fitView({ nodes: focus && candidates.length ? candidates : undefined, maxZoom: 1.25, padding: .12 });
    });
    return () => cancelAnimationFrame(frame);
  }, [ready, width, height, layout, focus, fitView, getNodes, getEdges, cameraKey, expanded, holding, setViewport]);
  return null;
}

export function ChatGraph({ graphId, holding, historyControl, onReference, nodes, edges, focus, expanded, onExpand, onHide }: ChatGraphData & {
  graphId:string; holding:boolean;
  historyControl?: React.ReactNode;
  onReference?: (node:{id:string;label:string;candidate:boolean})=>void;
  focus: number; expanded: boolean; onExpand: () => void; onHide: () => void;
}) {
  const preview = useMemo(() => nodes.map(node => ({
    ...node, selected: false, draggable: false, connectable: false, selectable: false,
    data: { ...node.data, readOnly: true, v1Editable: false, hasChildren: false,
      collapsed: false, onToggleCollapse: undefined },
  })), [nodes]);
  const links = useMemo(() => edges.map(edge => ({
    ...edge, selected: false, data: { ...edge.data, readOnly: true, onSelect: undefined },
  })), [edges]);
  const layout = JSON.stringify(nodes.map(node => [node.id, node.position.x, node.position.y, node.data.label]).sort());
  return <section className="ai-graph" aria-label="实时图谱">
    <header>
      <strong><Network size={16}/>实时图谱</strong>
      <small>虚线为候选{!historyControl && onReference && " · 点击节点引用"}</small>{historyControl}
      <button aria-label={expanded ? '还原视窗' : '放大图谱'} title={expanded ? '还原视窗' : '放大图谱'}
        onClick={onExpand}>{expanded ? <Minimize2 size={16}/> : <Maximize2 size={16}/>}</button>
      <button aria-label="收起图谱" title="收起图谱" onClick={onHide}><PanelLeftClose size={16}/></button>
    </header>
    <div className="ai-map">
      <ReactFlowProvider>
        <ReactFlow onNodeClick={(_,node)=>onReference?.({id:node.id,label:String(node.data.label),candidate:!!node.data.studioCandidate})} id="chat-graph" nodes={preview} edges={links} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
          nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} edgesUpdatable={false}
          deleteKeyCode={null} minZoom={.04} nodesFocusable={false} edgesFocusable={false}>
          <Background id="chat-grid" color="#bcd6ce" gap={20}/>
          <FitGraph layout={layout} focus={focus} graphId={graphId} holding={holding} expanded={expanded}/>
          <Controls showInteractive={false} position="bottom-left" fitViewOptions={{ maxZoom: 1.25, padding: .12 }}/>
        </ReactFlow>
      </ReactFlowProvider>
      {!nodes.length && <p>暂无可见节点，生成候选后会在这里显示。</p>}
    </div>
  </section>;
}
