import { MarkerType, type Edge, type Node } from 'reactflow';
import type { GraphProjection } from './projectGraph';
import type { GraphSnapshot } from './types';
import type { ChangeOperation, GraphChangeSet } from './changeSetTypes';

export interface ChangeSetProjection extends GraphProjection {
  candidateNodeIds: ReadonlySet<string>;
  candidateEdgeIds: ReadonlySet<string>;
  operationTargetIds: ReadonlyMap<string, string>;
}

const relationTypes = new Set(['CREATE_RELATION', 'UPDATE_RELATION', 'DELETE_RELATION',
  'RESTORE_RELATION', 'RELATION_ENDPOINT_REBIND']);
const visibleCandidate = (operation: ChangeOperation) => operation.status !== 'REJECTED' && operation.status !== 'APPLIED';
const candidateColor = (operation: ChangeOperation) => operation.status === 'CONFLICT' ? '#dc2626'
  : operation.status === 'BLOCKED' ? '#d97706' : '#7c3aed';

/**
 * Adds a visual candidate layer without mutating either the formal snapshot or its projection.
 * Candidate identities are kept outside GraphSnapshot until the atomic apply response is confirmed.
 */
export function projectChangeSet(snapshot: GraphSnapshot, formal: GraphProjection,
  changeSet: GraphChangeSet | null): ChangeSetProjection {
  if (!changeSet) return { ...formal, candidateNodeIds: new Set(), candidateEdgeIds: new Set(),
    operationTargetIds: new Map() };

  const nodes: Node[] = [...formal.nodes];
  const edges: Edge[] = [...formal.edges];
  const candidateNodeIds = new Set<string>();
  const candidateEdgeIds = new Set<string>();
  const operationTargetIds = new Map<string, string>();
  const formalNodeIds = new Set(snapshot.concepts.map(concept => concept.id));
  const operations = new Map(changeSet.operations.map(operation => [operation.id, operation]));
  const tempProducer = new Map(changeSet.operations.filter(operation => operation.tempEntityId)
    .map(operation => [operation.tempEntityId!, operation]));

  const endpoint = (ref: string | null): string | null => {
    if (!ref) return null;
    const producer = tempProducer.get(ref);
    if (!producer) return formalNodeIds.has(ref) ? ref : null;
    if (producer.operationType === 'BIND_CONCEPT') return producer.targetEntityId;
    return visibleCandidate(producer) ? producer.tempEntityId : null;
  };

  const nextCandidatePosition = (index: number, targetId?: string | null) => {
    const target = targetId ? formal.nodes.find(node => node.id === targetId) : null;
    return target ? { x: target.position.x + 40, y: target.position.y + 65 }
      : { x: (index % 5) * 230, y: 500 + Math.floor(index / 5) * 110 };
  };

  let conceptIndex = 0;
  for (const operation of changeSet.operations) {
    if (!visibleCandidate(operation) || relationTypes.has(operation.operationType)) continue;
    const targetId = operation.operationType === 'CREATE_CONCEPT' ? operation.tempEntityId
      : operation.operationType === 'BIND_CONCEPT' ? operation.targetEntityId : operation.targetEntityId;
    if (!targetId) continue;
    const nodeId = operation.operationType === 'CREATE_CONCEPT' ? targetId : `candidate:${operation.id}`;
    const current = snapshot.concepts.find(concept => concept.id === operation.targetEntityId);
    const label = operation.operationType === 'BIND_CONCEPT'
      ? `绑定：${operation.label ?? operation.tempEntityId?.slice(0, 8) ?? '候选'} → ${current?.label ?? '现有概念'}`
      : operation.operationType === 'DELETE_CONCEPT' ? `删除：${current?.label ?? operation.targetEntityId?.slice(0, 8)}`
      : operation.label ?? current?.label ?? '候选概念';
    const color = candidateColor(operation);
    nodes.push({
      id: nodeId, type: 'custom', position: nextCandidatePosition(conceptIndex++, operation.targetEntityId),
      data: { label, readOnly: true, v1Editable: false, candidateOperationId: operation.id,
        candidateStatus: operation.status },
      draggable: false, connectable: false,
      style: { opacity: .78, border: `2px dashed ${color}`, borderRadius: 10, background: '#faf5ff' },
    });
    candidateNodeIds.add(nodeId);
    operationTargetIds.set(operation.id, nodeId);
  }

  for (const operation of changeSet.operations) {
    if (!visibleCandidate(operation) || !relationTypes.has(operation.operationType)) continue;
    const current = snapshot.relations.find(relation => relation.id === operation.targetEntityId);
    const source = endpoint(operation.sourceRefId ?? current?.sourceConceptId ?? null);
    const target = endpoint(operation.targetRefId ?? current?.targetConceptId ?? null);
    if (!source || !target) continue;
    const edgeId = `candidate:${operation.id}`;
    const color = candidateColor(operation);
    edges.push({
      id: edgeId, source, target, type: 'custom', sourceHandle: 'right', targetHandle: 'left',
      data: { label: operation.operationType === 'DELETE_RELATION'
        ? `删除：${current?.label ?? ''}` : operation.relationLabel ?? current?.label ?? '',
      readOnly: true, color, candidateOperationId: operation.id },
      label: operation.relationLabel ?? current?.label ?? '',
      style: { stroke: color, strokeDasharray: '7 5', opacity: .8 },
      markerEnd: { type: MarkerType.ArrowClosed, color },
    });
    candidateEdgeIds.add(edgeId);
    operationTargetIds.set(operation.id, edgeId);
  }

  // A missing operation dependency remains visible in the list, never silently removed from the overlay model.
  for (const operation of changeSet.operations) for (const dependency of operation.dependsOn)
    if (!operations.has(dependency)) operationTargetIds.delete(operation.id);
  return { ...formal, nodes, edges, candidateNodeIds, candidateEdgeIds, operationTargetIds };
}
