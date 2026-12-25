export type Decision = 'APPROVED' | 'REJECTED';

interface ReviewOperation {
  id: string;
  kind: string;
  source?: string;
  target?: string;
  participants?: { concept_operation: string | null }[];
  blockers?: string[];
  depends_on?: string[];
}

export function reviewExecution(operation: ReviewOperation, decisions: Record<string, Decision>) {
  if (decisions[operation.id] === 'REJECTED') return { status: 'EXCLUDED', reasons: [] };
  const requirements = operation.depends_on ?? (operation.kind === 'CREATE_RELATION' || operation.kind === 'BIND_RELATION'
    ? [operation.source, operation.target] : (operation.participants ?? []).map(item => item.concept_operation));
  const reasons = [...(operation.blockers ?? [])];
  if (requirements.some(id => id && (decisions[id] === 'REJECTED'
    || (decisions[operation.id] === 'APPROVED' && !decisions[id])))) {
    reasons.push(operation.depends_on ? '恢复依赖尚未全部批准' : operation.kind.endsWith('_ASSERTION')
      ? '参与概念尚未全部批准' : '关系端点尚未全部批准');
  }
  return { status: reasons.length ? 'BLOCKED' : decisions[operation.id] === 'APPROVED' ? 'READY' : 'WAITING',
    reasons };
}
