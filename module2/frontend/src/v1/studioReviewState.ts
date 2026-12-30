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

// Finalize expects a complete decision map, including filtered and off-page rows.
export function reviewSubmission(operations: ReviewOperation[], choices: Record<string, Decision>) {
  const decisions: Record<string, Decision> = Object.fromEntries(operations.map(({ id }) =>
    [id, choices[id] === 'APPROVED' ? 'APPROVED' : 'REJECTED']));
  const blocked = new Map<string, ReturnType<typeof reviewExecution>>();
  // A skipped restore operation can invalidate another selection transitively.
  let changed;
  do {
    changed = false;
    for (const op of operations) {
      if (decisions[op.id] !== 'APPROVED') continue;
      const result = reviewExecution(op, decisions);
      if (result.status !== 'BLOCKED') continue;
      blocked.set(op.id, result);
      decisions[op.id] = 'REJECTED';
      changed = true;
    }
  } while (changed);
  const count = Object.values(decisions).filter(v => v === 'APPROVED').length;
  const rejectAll = operations.length > 0 && operations.every(op => choices[op.id] === 'REJECTED');
  return { decisions, blocked, count, rejectAll };
}
