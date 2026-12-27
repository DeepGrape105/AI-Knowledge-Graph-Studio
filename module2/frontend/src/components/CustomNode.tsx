import { memo, useState, useRef, useEffect, useCallback } from 'react';
import { Handle, Position } from 'reactflow';
import { getClosestHandle } from '../utils/graphUtils';

declare global {
  interface Window {
    __rfConnecting: boolean;
  }
}

interface CustomNodeProps {
  data: { label: string; studioCandidate?: boolean; assertion?: boolean; collapsed?: boolean; childCount?: number; hasChildren?: boolean; readOnly?: boolean;
    onToggleCollapse?: (id: string) => void; v1Editable?: boolean };
  selected: boolean;
  id: string;
}

const CustomNodeComponent = ({ data, selected, id }: CustomNodeProps) => {
  const [isHovered, setIsHovered] = useState(false);
  const [isConnectingFrom, setIsConnectingFrom] = useState(false);
  const [sourceHighlight, setSourceHighlight] = useState<string | null>(null);
  const [targetHighlight, setTargetHighlight] = useState<string | null>(null);
  const [closestHandle, setClosestHandle] = useState<string | null>(null);
  const [hasChildren, setHasChildren] = useState(false);
  const nodeRef = useRef<HTMLDivElement>(null);

  const isCollapsed = data.collapsed;
  const childCount = data.childCount;

  // 检测是否有子节点
  useEffect(() => {
    if (typeof data.hasChildren === 'boolean') {
      setHasChildren(data.hasChildren);
      return;
    }
    const checkChildren = () => {
      const storedEdges = (window as any).__rfEdges;
      if (storedEdges) {
        const hasChildEdges = storedEdges.some((e: any) => e.source === id);
        setHasChildren(hasChildEdges);
      }
    };
    checkChildren();
    window.addEventListener('rf-edges-updated', checkChildren);
    return () => window.removeEventListener('rf-edges-updated', checkChildren);
  }, [id, data.hasChildren]);

  useEffect(() => {
    const handleConnectStart = (event: CustomEvent) => {
      if (event.detail.sourceId === id) {
        setSourceHighlight(event.detail.handleId);
        setIsConnectingFrom(true);
      }
    };
    const handleConnectMove = (event: CustomEvent) => {
      if (event.detail.targetId === id && event.detail.handleId) {
        setTargetHighlight(event.detail.handleId);
      } else if (event.detail.targetId !== id) {
        setTargetHighlight(null);
      }
    };
    const handleConnectEnd = () => {
      setSourceHighlight(null);
      setTargetHighlight(null);
      setIsConnectingFrom(false);
    };

    window.addEventListener('rf-connect-start', handleConnectStart as EventListener);
    window.addEventListener('rf-connect-move', handleConnectMove as EventListener);
    window.addEventListener('rf-connect-end', handleConnectEnd);
    return () => {
      window.removeEventListener('rf-connect-start', handleConnectStart as EventListener);
      window.removeEventListener('rf-connect-move', handleConnectMove as EventListener);
      window.removeEventListener('rf-connect-end', handleConnectEnd);
    };
  }, [id]);

  // 监听鼠标移动，计算最近的锚点
  useEffect(() => {
    if (!nodeRef.current || !isHovered) {
      setClosestHandle(null);
      return;
    }

    const handleGlobalMouseMove = (e: MouseEvent) => {
      if (!nodeRef.current) return;
      const rect = nodeRef.current.getBoundingClientRect();
      const closest = getClosestHandle(e.clientX, e.clientY, rect.left, rect.top, rect.width, rect.height);
      setClosestHandle(closest);
    };

    window.addEventListener('mousemove', handleGlobalMouseMove);
    return () => {
      window.removeEventListener('mousemove', handleGlobalMouseMove);
    };
  }, [isHovered]);

  const isHighlighted = (handleId: string) => {
    // 连线过程中的高亮
    if (sourceHighlight === handleId || targetHighlight === handleId) return true;
    // 鼠标靠近时的高亮
    if (isHovered && closestHandle === handleId && !window.__rfConnecting) return true;
    return false;
  };

  const showHandles = !data.readOnly && (isHovered || isConnectingFrom || selected);

  const getHandleStyle = (handleId: string) => {
    const active = isHighlighted(handleId);
    if (!showHandles && !active) {
      return { opacity: 0, pointerEvents: 'none' as const };
    }
    let bgColor = '#8E8E93';
    if (active) {
      bgColor = '#FF9F0A';
    } else if (isHovered) {
      bgColor = '#007AFF';
    }
    return {
      background: bgColor,
      width: active ? 12 : (isHovered ? 10 : 8),
      height: active ? 12 : (isHovered ? 10 : 8),
      transition: 'all 0.2s cubic-bezier(0.25, 0.1, 0.25, 1)',
      opacity: 1,
      pointerEvents: 'auto' as const,
      border: '2px solid white',
      boxShadow: '0 1px 2px rgba(0,0,0,0.1)',
    };
  };

  // 派发节点悬停事件（用于触发预览浮窗和预加载）
  const dispatchHoverEvent = useCallback((eventType: 'enter' | 'leave' | 'move', e?: { clientX: number; clientY: number }) => {
    const detail: any = { nodeId: id, nodeName: data.label };
    if (e) {
      detail.x = e.clientX;
      detail.y = e.clientY;
    }
    window.dispatchEvent(new CustomEvent(`node-hover-${eventType}`, { detail }));
  }, [id, data.label]);

  return (
    <div
      ref={nodeRef}
      style={{
        background: '#FFFFFF',
        border: data.studioCandidate ? (data.assertion ? '1.5px dashed #8257bd' : '1.5px dashed #088375')
          : selected ? '1.5px solid #FF9F0A' : '1px solid #E5E5EA',
        borderRadius: 10,
        padding: '8px 16px',
        minWidth: 70,
        maxWidth: 204,
        overflowWrap: 'anywhere',
        textAlign: 'center',
        position: 'relative',
        boxShadow: isHovered ? '0 2px 8px rgba(0,0,0,0.08)' : '0 1px 2px rgba(0,0,0,0.04)',
        cursor: 'pointer',
        transition: 'all 0.2s cubic-bezier(0.25, 0.1, 0.25, 1)',
        fontSize: 13,
        fontWeight: 500,
        color: '#1C1C1E',
        fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif',
      }}
      onMouseEnter={(e) => {
        setIsHovered(true);
        dispatchHoverEvent('enter', e);
      }}
      onMouseLeave={() => {
        setIsHovered(false);
        setClosestHandle(null);
        dispatchHoverEvent('leave');
      }}
      onMouseMove={(e) => {
        dispatchHoverEvent('move', e);
      }}
    >
      {/* 四个源锚点 */}
      <Handle
        type="source"
        position={Position.Top}
        id="top"
        data-handleid="top"
        style={{
          ...getHandleStyle('top'),
          pointerEvents: data.v1Editable ? 'none' : getHandleStyle('top').pointerEvents,
          top: -8,
          left: '50%',
          transform: 'translateX(-50%)',
          zIndex: 10,
        }}
      />
      <Handle
        type="source"
        position={Position.Bottom}
        id="bottom"
        data-handleid="bottom"
        style={{
          ...getHandleStyle('bottom'),
          pointerEvents: data.v1Editable ? 'none' : getHandleStyle('bottom').pointerEvents,
          bottom: -8,
          left: '50%',
          transform: 'translateX(-50%)',
          zIndex: 10,
        }}
      />
      <Handle
        type="source"
        position={Position.Left}
        id="left"
        data-handleid="left"
        style={{
          ...getHandleStyle('left'),
          pointerEvents: data.v1Editable ? 'none' : getHandleStyle('left').pointerEvents,
          left: -8,
          top: '50%',
          transform: 'translateY(-50%)',
          zIndex: 10,
        }}
      />
      <Handle
        type="source"
        position={Position.Right}
        id="right"
        data-handleid="right"
        style={{
          ...getHandleStyle('right'),
          right: -8,
          top: '50%',
          transform: 'translateY(-50%)',
          zIndex: 10,
        }}
      />

      {/* 目标锚点（透明接收器） */}
      <Handle type="target" position={Position.Top} id="top" data-handleid="top" style={{ opacity: 0, top: -8, left: '50%', transform: 'translateX(-50%)', pointerEvents: data.readOnly || data.v1Editable ? 'none' : 'auto', width: 12, height: 12 }} />
      <Handle type="target" position={Position.Bottom} id="bottom" data-handleid="bottom" style={{ opacity: 0, bottom: -8, left: '50%', transform: 'translateX(-50%)', pointerEvents: data.readOnly || data.v1Editable ? 'none' : 'auto', width: 12, height: 12 }} />
      <Handle type="target" position={Position.Left} id="left" data-handleid="left" style={{ opacity: 0, left: -8, top: '50%', transform: 'translateY(-50%)', pointerEvents: data.readOnly ? 'none' : 'auto', width: 12, height: 12 }} />
      <Handle type="target" position={Position.Right} id="right" data-handleid="right" style={{ opacity: 0, right: -8, top: '50%', transform: 'translateY(-50%)', pointerEvents: data.readOnly || data.v1Editable ? 'none' : 'auto', width: 12, height: 12 }} />

      <div style={{ fontSize: 13, fontWeight: 500, letterSpacing: '-0.2px' }}>{data.label}</div>

      {/* 折叠/展开按钮 */}
      {(hasChildren || isCollapsed) && (
        <div
          onClick={(e) => {
            e.stopPropagation();
            if (data.onToggleCollapse) data.onToggleCollapse(id);
            else window.dispatchEvent(new CustomEvent('node-collapse-toggle', { detail: { nodeId: id } }));
          }}
          style={{
            position: 'absolute',
            bottom: -8,
            left: '50%',
            transform: 'translateX(-50%)',
            width: 16,
            height: 16,
            borderRadius: '50%',
            background: '#1E293B',
            color: '#FFFFFF',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            cursor: 'pointer',
            boxShadow: '0 1px 2px rgba(0,0,0,0.2)',
            fontSize: 11,
            fontWeight: 'bold',
            zIndex: 20,
            transition: 'all 0.15s ease',
          }}
          title={isCollapsed ? `展开 ${childCount} 个子节点` : '折叠'}
        >
          {isCollapsed ? `+${childCount}` : '−'}
        </div>
      )}

      {/* 折叠指示器（无子节点但被折叠时显示虚线边框） */}
      {isCollapsed && (
        <div
          style={{
            position: 'absolute',
            inset: -2,
            borderRadius: 12,
            border: '2px dashed #8E8E93',
            pointerEvents: 'none',
            opacity: 0.5,
          }}
        />
      )}
    </div>
  );
};

export const CustomNode = memo(CustomNodeComponent);
