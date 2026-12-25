import type { Concept, ConceptPosition, GraphSnapshot, Relation } from './types';

/** Domain operations contain no React Flow nodes or edges. */
export type EditCommand =
  | { kind: 'createConcept'; concept: Concept }
  | { kind: 'updateConcept'; concept: Concept }
  | { kind: 'deleteConcept'; id: string }
  | { kind: 'restoreConcept'; concept: Concept; relations: Relation[]; position?: ConceptPosition }
  | { kind: 'createRelation'; relation: Relation }
  | { kind: 'updateRelation'; relation: Relation }
  | { kind: 'deleteRelation'; id: string }
  | { kind: 'restoreRelation'; relation: Relation }
  | { kind: 'moveConcept'; position: ConceptPosition; previousPosition?: ConceptPosition }
  | { kind: 'layoutPositions'; positions: ConceptPosition[]; removeIds: string[] }
  | { kind: 'updateAnnotation'; conceptId: string; content: string };

export type RevisionDomain = 'knowledge' | 'annotation' | 'view';
export const containsRichMedia = (content: string): boolean =>
  /<img\b|data-(?:attachment|file|blob)\b|contenteditable\s*=\s*['"]?false/i.test(content);
export const commandDomain = (command: EditCommand): RevisionDomain =>
  command.kind === 'moveConcept' || command.kind === 'layoutPositions'
    ? 'view' : command.kind === 'updateAnnotation' ? 'annotation' : 'knowledge';
export interface QueuedCommand { operationId: string; command: EditCommand; expectedRevision: number; attempted?: boolean }
/** Only a never-sent tail move may be replaced; its operation identity and revision stay stable. */
export function coalesceUnsentMove(queue: readonly QueuedCommand[], command: EditCommand): QueuedCommand[] | null {
  const tail = queue.at(-1);
  if (command.kind !== 'moveConcept' || tail?.attempted || tail?.command.kind !== 'moveConcept'
    || tail.command.position.conceptId !== command.position.conceptId) return null;
  return [...queue.slice(0, -1), { ...tail, command }];
}
export const revisionField = (command: EditCommand): 'knowledgeRevision' | 'annotationRevision' | 'viewRevision' =>
  `${commandDomain(command)}Revision` as 'knowledgeRevision' | 'annotationRevision' | 'viewRevision';
export function expectedRevisionFor(snapshot: GraphSnapshot, pending: readonly QueuedCommand[], command: EditCommand) {
  return snapshot.graph[revisionField(command)] + pending.filter(item =>
    commandDomain(item.command) === commandDomain(command)).length;
}
export function errorCategory(status?: number): 'invalid' | 'forbidden' | 'missing' | 'conflict' | 'server' | 'network' {
  if (status === 400) return 'invalid';
  if (status === 403) return 'forbidden';
  if (status === 404) return 'missing';
  if (status === 409) return 'conflict';
  if (status && status >= 500) return 'server';
  return 'network';
}

export function applyCommand(snapshot: GraphSnapshot, command: EditCommand): GraphSnapshot {
  if (command.kind === 'layoutPositions') {
    const updated = new Map(snapshot.positions.map(position => [position.conceptId, position]));
    command.positions.forEach(position => updated.set(position.conceptId, position));
    command.removeIds.forEach(id => updated.delete(id));
    return { ...snapshot, positions: [...updated.values()] };
  }
  if (command.kind === 'moveConcept') {
    const positions = [...snapshot.positions];
    const index = positions.findIndex(item => item.conceptId === command.position.conceptId);
    if (index >= 0) positions[index] = command.position;
    else positions.push(command.position);
    return { ...snapshot, positions };
  }
  if (command.kind === 'updateAnnotation') return snapshot;
  const graph = { ...snapshot.graph };
  const concepts = [...snapshot.concepts];
  const relations = [...snapshot.relations];
  const positions = [...snapshot.positions];
  switch (command.kind) {
    case 'createConcept': case 'restoreConcept':
      if (!concepts.some(item => item.id === command.concept.id)) concepts.push(command.concept);
      if (command.kind === 'restoreConcept') {
        for (const relation of command.relations)
          if (!relations.some(item => item.id === relation.id)) relations.push(relation);
        if (command.position && !positions.some(item => item.conceptId === command.position?.conceptId))
          positions.push(command.position);
      }
      break;
    case 'updateConcept': {
      const index = concepts.findIndex(item => item.id === command.concept.id);
      if (index >= 0) concepts[index] = command.concept;
      break;
    }
    case 'deleteConcept':
      return { ...snapshot, concepts: concepts.filter(item => item.id !== command.id),
        relations: relations.filter(item => item.sourceConceptId !== command.id && item.targetConceptId !== command.id),
        positions: positions.filter(item => item.conceptId !== command.id) };
    case 'createRelation': case 'restoreRelation':
      if (!relations.some(item => item.id === command.relation.id)) relations.push(command.relation);
      break;
    case 'updateRelation': {
      const index = relations.findIndex(item => item.id === command.relation.id);
      if (index >= 0) relations[index] = command.relation;
      break;
    }
    case 'deleteRelation':
      return { ...snapshot, relations: relations.filter(item => item.id !== command.id) };
  }
  return { ...snapshot, graph, concepts, relations, positions };
}

export function inverseCommand(snapshot: GraphSnapshot, command: EditCommand, priorNote = ''): EditCommand | null {
  switch (command.kind) {
    case 'createConcept': return { kind: 'deleteConcept', id: command.concept.id };
    case 'updateConcept': {
      const concept = snapshot.concepts.find(item => item.id === command.concept.id);
      return concept ? { kind: 'updateConcept', concept } : null;
    }
    case 'deleteConcept': {
      const concept = snapshot.concepts.find(item => item.id === command.id);
      return concept ? { kind: 'restoreConcept', concept, relations: snapshot.relations.filter(item =>
        item.sourceConceptId === command.id || item.targetConceptId === command.id),
        position: snapshot.positions.find(item => item.conceptId === command.id) } : null;
    }
    case 'restoreConcept': return { kind: 'deleteConcept', id: command.concept.id };
    case 'createRelation': return { kind: 'deleteRelation', id: command.relation.id };
    case 'updateRelation': {
      const relation = snapshot.relations.find(item => item.id === command.relation.id);
      return relation ? { kind: 'updateRelation', relation } : null;
    }
    case 'deleteRelation': {
      const relation = snapshot.relations.find(item => item.id === command.id);
      return relation ? { kind: 'restoreRelation', relation } : null;
    }
    case 'restoreRelation': return { kind: 'deleteRelation', id: command.relation.id };
    case 'moveConcept': {
      const position = snapshot.positions.find(item => item.conceptId === command.position.conceptId);
      return position || command.previousPosition ? { kind: 'moveConcept', position: position ?? command.previousPosition! } : null;
    }
    case 'layoutPositions': {
      const ids = new Set([...command.positions.map(item => item.conceptId), ...command.removeIds]);
      return { kind: 'layoutPositions', positions: snapshot.positions.filter(item => ids.has(item.conceptId)),
        removeIds: [...ids].filter(id => !snapshot.positions.some(item => item.conceptId === id)) };
    }
    case 'updateAnnotation': return { kind: 'updateAnnotation', conceptId: command.conceptId, content: priorNote };
  }
}
