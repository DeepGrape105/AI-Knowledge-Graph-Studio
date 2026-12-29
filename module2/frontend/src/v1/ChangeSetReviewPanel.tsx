import { relationTypes } from './relationTypes';
import type { FormEvent } from 'react';
import type { GraphChangeSet, ChangeSetDetail, ChangeOperation, OperationDetail, ChangeOperationEdit, ReviewDecision,
  SemanticReviewReport } from './changeSetTypes';
import { canReviewAll, hasCandidateSnapshot, isAssertionOperation } from './reviewSnapshot';
import type { GraphSnapshot } from './types';

interface Props {
  snapshot: GraphSnapshot;
  changeSets: GraphChangeSet[];
  changeSet: ChangeSetDetail | null;
  selectedChangeSetId: string | null;
  detailLoading: boolean;
  detailError: string | null;
  selectedOperationId: string | null;
  report: SemanticReviewReport | null;
  busy: boolean;
  targetReady: boolean;
  applyUnknown: boolean;
  manualEditsPending: boolean;
  onSelectChangeSet: (id: string) => void;
  onSelectOperation: (id: string) => void;
  onDecision: (operation: OperationDetail, decision: ReviewDecision, rationale?: string) => void;
  onDecideAll: (decision: ReviewDecision) => void;
  onEdit: (operationId: string, edit: ChangeOperationEdit) => void;
  onReview: () => void;
  onApply: () => void;
  onReload: () => void;
  onExit: () => void;
}

const operationLabels: Record<string, string> = {
  CREATE_CONCEPT: '新增概念', UPDATE_CONCEPT: '修改概念', DELETE_CONCEPT: '删除概念', BIND_CONCEPT: '绑定身份',
  CREATE_RELATION: '新增关系', UPDATE_RELATION: '修改关系', DELETE_RELATION: '删除关系',
  RESTORE_CONCEPT: '恢复概念', RESTORE_RELATION: '恢复关系',
  RELATION_ENDPOINT_REBIND: '重绑端点',
  CREATE_ASSERTION: '新增多元事实', UPDATE_ASSERTION: '修改多元事实',
  DELETE_ASSERTION: '删除多元事实',
};
const statusLabels: Record<string, string> = {
  PENDING: '待审核', APPROVED: '可提交', REJECTED: '已拒绝', BLOCKED: '被依赖阻塞', CONFLICT: '并发/语义冲突', APPLIED: '已应用',
};

function currentValue(snapshot: GraphSnapshot, operation: ChangeOperation) {
  if (operation.operationType.includes('CONCEPT'))
    return snapshot.concepts.find(item => item.id === operation.targetEntityId) ?? null;
  return snapshot.relations.find(item => item.id === operation.targetEntityId) ?? null;
}

interface CandidateEvidence { sourceId: string; title: string; url: string; excerpt: string;
  verificationStatus: 'VERIFIED' | 'UNVERIFIED' | 'CONFLICTED'; documentId?: string; chunkId?: string;
  sectionPath?: string; startOffset?: number; endOffset?: number; pageNumber?: number | null;
  context?: string; supportType?: 'DIRECT' | 'INFERRED' | 'INSUFFICIENT' | 'CONFLICTED' }

function candidateEvidence(operation: ChangeOperation): CandidateEvidence[] {
  const value = operation.proposedFields.evidence;
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is CandidateEvidence => !!item && typeof item === 'object'
    && typeof (item as CandidateEvidence).sourceId === 'string'
    && typeof (item as CandidateEvidence).title === 'string'
    && typeof (item as CandidateEvidence).url === 'string');
}

function operationTitle(operation: ChangeOperation) {
  return operation.label || operation.relationLabel || operation.targetEntityId?.slice(0, 8)
    || operation.tempEntityId?.slice(0, 8) || operation.id.slice(0, 8);
}

export function ChangeSetReviewPanel({ snapshot, changeSets, changeSet, selectedChangeSetId, detailLoading,
  detailError, selectedOperationId, report, busy, targetReady,
  applyUnknown, manualEditsPending, onSelectChangeSet, onSelectOperation, onDecision, onDecideAll, onEdit,
  onReview, onApply, onReload, onExit }: Props) {
  const selected = changeSet?.operations.find(operation => operation.id === selectedOperationId) ?? null;
  const selectedEvidence = selected ? candidateEvidence(selected) : [];
  const counts = changeSet?.operations.reduce((value, operation) => {
    value[operation.status] = (value[operation.status] ?? 0) + 1;
    return value;
  }, {} as Record<string, number>) ?? {};
  const approved = changeSet?.operations.filter(operation => operation.status === 'APPROVED').length ?? 0;

  const editSelected = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!selected || isAssertionOperation(selected)) return;
    const data = new FormData(event.currentTarget);
    const conceptOperation = data.get('conceptOperation')?.toString();
    const edit: ChangeOperationEdit = selected.operationType.includes('CONCEPT') || selected.operationType === 'BIND_CONCEPT'
      ? {
        operationType: conceptOperation === 'BIND_CONCEPT' ? 'BIND_CONCEPT' : selected.operationType === 'BIND_CONCEPT'
          ? 'CREATE_CONCEPT' : selected.operationType,
        targetEntityId: conceptOperation === 'BIND_CONCEPT' ? data.get('targetEntityId')?.toString() || null : selected.targetEntityId,
        label: data.get('label')?.toString() ?? selected.label,
        definition: data.get('definition')?.toString() ?? selected.definition,
        disambiguation: data.get('disambiguation')?.toString() ?? selected.disambiguation,
        proposedFields: selected.proposedFields,
      } : {
        operationType: selected.operationType,
        targetEntityId: selected.targetEntityId,
        sourceRefId: data.get('sourceRefId')?.toString() || selected.sourceRefId,
        targetRefId: data.get('targetRefId')?.toString() || selected.targetRefId,
        relationLabel: data.get('relationLabel')?.toString() ?? selected.relationLabel,
        relationCategory: data.get('relationCategory')?.toString() ?? selected.relationCategory,
        proposedFields: selected.proposedFields,
      };
    onEdit(selected.id, edit);
  };

  return <aside className="v1-inspector v1-review-panel" aria-label="候选变更审查">
    <div className="v1-review-heading"><h2>候选变更审查</h2>
      <button type="button" onClick={onReload} disabled={busy}>重新核对</button>
      <button type="button" onClick={onExit}>退出审查</button></div>
    <label htmlFor="v1-changeset-select">ChangeSet</label>
    <select id="v1-changeset-select" value={selectedChangeSetId ?? ''}
      onChange={event => onSelectChangeSet(event.target.value)} disabled={busy}>
      <option value="">选择候选集</option>
      {changeSets.map(item => <option key={item.id} value={item.id}>{item.sourceType} · {item.status} · {item.id.slice(0, 8)}</option>)}
    </select>
    {detailLoading && <p role="status">正在读取候选详情，审核暂不可用。</p>}
    {detailError && <p role="alert">{detailError} 请重新核对后再审核。</p>}
    {!changeSet && !detailLoading && !detailError && <p>当前图谱没有可审查的候选集。候选由后端 Agent 或测试夹具产生，工作台不会伪装 AI 生成。</p>}
    {changeSet && <>
      {changeSet.operations.some(operation => operation.status !== 'APPLIED'
        && !hasCandidateSnapshot(operation))
        && <p role="alert">候选审批快照不完整，请重新核对；审核已暂停。</p>}
      {changeSet.operations.some(isAssertionOperation)
        && <p role="status">多元事实以完整聚合为单位审核；内部参与者、关系和 Evidence 随同一操作应用。</p>}
      <p className="v1-review-counts">可提交 {approved} · 阻塞 {counts.BLOCKED ?? 0} · 冲突 {counts.CONFLICT ?? 0} · 已应用 {counts.APPLIED ?? 0}</p>
      <p>基于知识版本 {changeSet.baseKnowledgeRevision}；当前版本 {snapshot.graph.knowledgeRevision}</p>
      <div className="v1-review-actions">
        <button type="button" onClick={() => onDecideAll('APPROVED')}
          disabled={busy || detailLoading || !!detailError || !targetReady || !canReviewAll(changeSet)}>接受全部合法项</button>
        <button type="button" onClick={onReview} disabled={busy || !targetReady}>语义复核</button>
      </div>
      <ol className="v1-change-list">
        {changeSet.operations.map(operation => <li key={operation.id} className={`v1-change--${operation.status.toLowerCase()}`}>
          <button type="button" className={operation.id === selectedOperationId ? 'active' : ''}
            onClick={() => onSelectOperation(operation.id)}>
            <strong>{operationLabels[operation.operationType]}</strong><span>{operationTitle(operation)}</span>
            <small>{statusLabels[operation.status]}{operation.conflictReason ? ` · ${operation.conflictReason}` : ''}</small>
          </button>
          <div className="v1-change-decisions">
            <button type="button" disabled={busy || detailLoading || !!detailError || !targetReady || operation.status === 'APPLIED' || !hasCandidateSnapshot(operation)} onClick={() => {
              const rationale = operation.reviewerConflict ? window.prompt('该项有语义冲突。请输入人工确认依据：') ?? '' : undefined;
              if (!operation.reviewerConflict || rationale) onDecision(operation, 'APPROVED', rationale);
            }}>接受</button>
            <button type="button" disabled={busy || detailLoading || !!detailError || !targetReady || operation.status === 'APPLIED' || !hasCandidateSnapshot(operation)}
              onClick={() => onDecision(operation, 'REJECTED')}>拒绝</button>
          </div>
        </li>)}
      </ol>
      {selected && isAssertionOperation(selected) && <section className="v1-candidate-evidence" aria-label="多元事实候选详情">
        <h3>完整多元事实候选（只读）</h3>
        {!selected.assertionReview && <p role="alert">完整事实快照不可用，请重新核对。</p>}
        {selected.assertionReview && <>
          <p>事实类型：{String(selected.proposedFields.factType ?? '删除意图')}；
            {selected.proposedFields.deleted === true ? '明确删除' : String(selected.proposedFields.description ?? '')}</p>
          <p>快照版本 {selected.candidateRevision} · SHA-256 {selected.candidateHash}</p>
          {selected.assertionReview.assertionTarget && <details><summary>当前正式事实</summary>
            <pre>{JSON.stringify(selected.assertionReview.assertionTarget, null, 2)}</pre></details>}
          <h4>参与者与身份</h4>
          <ol>{selected.assertionReview.participants.map(plan => {
            const member = Array.isArray(selected.proposedFields.participants)
              ? selected.proposedFields.participants.find(item => !!item && typeof item === 'object'
                && (item as { id?: string }).id === plan.participantId) as Record<string, unknown> | undefined : undefined;
            return <li key={plan.participantId}>{String(member?.role ?? '')} · {String(member?.mentionText ?? '')}
              {' · '}{plan.kind === 'UNRESOLVED' ? '待消歧' : plan.kind === 'PRODUCED_CONCEPT'
                ? `候选 Concept ${plan.plannedConceptId}（生产操作 ${plan.producerOperationId}）`
                : `现有 Concept ${String(plan.conceptFact?.label ?? '')}（${plan.plannedConceptId}，版本 ${String(plan.conceptFact?.entityVersion ?? '?')}）`}
            </li>;
          })}</ol>
          <h4>事实内部关系</h4><pre>{JSON.stringify(selected.proposedFields.relations, null, 2)}</pre>
          <h4>明确选择的 Evidence</h4>
          {!selected.assertionReview.evidence.length && <p>本版本没有选择 Evidence。</p>}
          {selected.assertionReview.evidence.map(item => <article key={`${item.evidenceId}-${item.participantRelationId ?? ''}-${item.relationType}`}>
            <strong>{item.relationType} · {item.evidenceScope}</strong>
            <p>Evidence {item.evidenceId}；内部关系 {item.participantRelationId ?? '完整事实'}</p>
            <p>来源 {String(item.evidenceFact.sourceRef ?? item.evidenceFact.sourceId ?? '不可读取')}；
              定位 {String(item.evidenceFact.locator ?? '未提供')}；
              状态 {String(item.evidenceFact.verificationStatus ?? '未知')}</p>
            <p>{String(item.evidenceFact.excerpt ?? '')}</p>
          </article>)}
          <details><summary>完整候选载荷与依赖</summary><pre>{JSON.stringify({ proposedFields: selected.proposedFields,
            dependsOn: selected.dependsOn, entityDependencies: selected.entityDependencies }, null, 2)}</pre></details>
        </>}
      </section>}
      {selected && !isAssertionOperation(selected) && <form key={`${selected.id}-${selected.operationType}-${selected.reviewDecision}-${selected.status}`}
        className="v1-change-editor" onSubmit={editSelected}>
        <h3>修改候选</h3>
        {(selected.operationType.includes('CONCEPT') || selected.operationType === 'BIND_CONCEPT') ? <>
          {(selected.operationType === 'CREATE_CONCEPT' || selected.operationType === 'BIND_CONCEPT') && <>
            <label htmlFor="v1-candidate-mode">身份处理</label>
            <select id="v1-candidate-mode" name="conceptOperation" defaultValue={selected.operationType === 'BIND_CONCEPT' ? 'BIND_CONCEPT' : 'CREATE_CONCEPT'}>
              <option value="CREATE_CONCEPT">保留为独立概念</option><option value="BIND_CONCEPT">绑定已有概念</option>
            </select>
            <label htmlFor="v1-bind-target">绑定目标</label>
            <select id="v1-bind-target" name="targetEntityId" defaultValue={selected.targetEntityId ?? ''}>
              <option value="">选择正式概念</option>
              {snapshot.concepts.map(concept => <option key={concept.id} value={concept.id}>{concept.label} · {concept.id.slice(0, 8)}</option>)}
            </select>
          </>}
          <label htmlFor="v1-candidate-label">名称</label><input id="v1-candidate-label" name="label" defaultValue={selected.label ?? ''} />
          <label htmlFor="v1-candidate-definition">定义</label><textarea id="v1-candidate-definition" name="definition" defaultValue={selected.definition ?? ''} />
          <label htmlFor="v1-candidate-disambiguation">消歧说明</label><input id="v1-candidate-disambiguation" name="disambiguation" defaultValue={selected.disambiguation ?? ''} />
        </> : <>
          <label htmlFor="v1-candidate-source">起点</label>
          <select id="v1-candidate-source" name="sourceRefId" defaultValue={selected.sourceRefId ?? ''}>
            {snapshot.concepts.map(concept => <option key={concept.id} value={concept.id}>{concept.label} · {concept.id.slice(0, 8)}</option>)}
            {changeSet.operations.filter(item => item.tempEntityId && (item.operationType === 'CREATE_CONCEPT' || item.operationType === 'BIND_CONCEPT'))
              .map(item => <option key={item.tempEntityId!} value={item.tempEntityId!}>候选：{operationTitle(item)}</option>)}
          </select>
          <label htmlFor="v1-candidate-target">终点</label>
          <select id="v1-candidate-target" name="targetRefId" defaultValue={selected.targetRefId ?? ''}>
            {snapshot.concepts.map(concept => <option key={concept.id} value={concept.id}>{concept.label} · {concept.id.slice(0, 8)}</option>)}
            {changeSet.operations.filter(item => item.tempEntityId && (item.operationType === 'CREATE_CONCEPT' || item.operationType === 'BIND_CONCEPT'))
              .map(item => <option key={item.tempEntityId!} value={item.tempEntityId!}>候选：{operationTitle(item)}</option>)}
          </select>
          <label htmlFor="v1-candidate-relation-label">关系标签</label><input id="v1-candidate-relation-label" name="relationLabel" defaultValue={selected.relationLabel ?? ''} />
          <label htmlFor="v1-candidate-category">关系类别</label>
          <select id="v1-candidate-category" name="relationCategory" defaultValue={selected.relationCategory ?? 'OTHER'}>
            {Object.entries(relationTypes).map(([category, text]) => <option key={category} value={category}>{text}</option>)}
          </select>
        </>}
        <button type="submit" disabled={busy || selected.status === 'APPLIED'}>保存候选修改并重算依赖</button>
        <details><summary>Base / Current / Proposed</summary>
          <h4>Base（实际读取）</h4><pre>{JSON.stringify(selected.entityDependencies.map(item => item.baseSnapshot), null, 2)}</pre>
          <h4>Current（当前正式知识）</h4><pre>{JSON.stringify(currentValue(snapshot, selected), null, 2)}</pre>
          <h4>Proposed（候选）</h4><pre>{JSON.stringify(selected.proposedFields, null, 2)}</pre>
        </details>
        <section className="v1-candidate-evidence">
          <h4>来源与证据</h4>
          {!selectedEvidence.length && <p><span className="v1-evidence v1-evidence--unverified">未验证</span> 此候选没有外部来源，需人工判断。</p>}
          {selectedEvidence.map(source => <article key={`${source.sourceId}-${source.chunkId ?? ''}-${source.startOffset ?? ''}`}>
            {source.url ? <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a> : <strong>{source.title}</strong>}
            <span className={`v1-evidence v1-evidence--${source.verificationStatus.toLowerCase()}`}>
              {source.verificationStatus === 'VERIFIED' ? source.documentId ? '引文与原文一致' : '已检索来源'
                : source.verificationStatus === 'CONFLICTED' ? '来源冲突' : '未验证'}
            </span>
            {(source.sectionPath || source.pageNumber || source.startOffset !== undefined) && <small className="v1-evidence-locator">
              {source.sectionPath || '无章节'}{source.pageNumber ? ` · 第 ${source.pageNumber} 页` : ''}
              {source.startOffset !== undefined ? ` · 字符 ${source.startOffset}–${source.endOffset}` : ''}
              {source.supportType ? ` · ${source.supportType}` : ''}
            </small>}
            <p>{source.excerpt}</p>{source.context && <details><summary>查看原文上下文</summary><pre>{source.context}</pre></details>}
          </article>)}
        </section>
      </form>}
      {report && <details open className="v1-review-report"><summary>SemanticMergeReviewer：{report.reviewer}</summary>
        <p>{report.summary}</p>{report.findings.map(finding => <div key={finding.operationId}>
          <strong>{finding.operationId.slice(0, 8)} · {finding.conflict ? '需人工确认' : '未发现语义冲突'}</strong>
          {!!finding.conflictPoints.length && <p>冲突：{finding.conflictPoints.join('；')}</p>}
          {!!finding.suggestedChanges.length && <p>建议：{finding.suggestedChanges.join('；')}</p>}
        </div>)}</details>}
      {manualEditsPending && <div className="v1-review-warning">存在尚未确认的本地 Knowledge 操作。候选应用已锁定，请先完成或恢复手动编辑队列。</div>}
      {applyUnknown && <div className="v1-review-warning">上次应用结果未知。将先读取服务端状态，再以同一幂等请求身份安全重试。</div>}
      <button type="button" className="v1-apply" onClick={onApply}
        disabled={busy || detailLoading || !!detailError || !targetReady || approved === 0 || manualEditsPending}>
        {applyUnknown ? '核对并重试应用' : `应用 ${approved} 项正式知识变更`}
      </button>
    </>}
  </aside>;
}
