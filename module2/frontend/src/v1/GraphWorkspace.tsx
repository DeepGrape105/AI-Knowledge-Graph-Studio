import { relationTypes, isCategoryCode } from './relationTypes';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactFlow, { MarkerType, Background, Controls, useReactFlow, type Connection, type Edge, type Node } from 'reactflow';
import { nodeTypes, edgeTypes } from '../flowConstants';
import { RichTextEditor } from '../components/RichTextEditor';
import { Brand, StudioArt } from '../components/StudioArt';
import { Plus, PanelLeft, SlidersHorizontal, History, Maximize, Undo2, Redo2, Ellipsis,
  RefreshCw, LogOut, Workflow, FolderOpen, MousePointer2, Pencil, Trash2 } from 'lucide-react';
import { getApiErrorMessage, graphV1Api, isApiConflict, isApiResultUnknown, pythonGraphService } from '../services/api';
import { privateStorageKey } from '../utils/privateStorage';
import { useReviewScene } from './reviewScene';
import { loadPreviewLayout, placePreview, storePreviewLayout } from './previewLayout';
import { leftToRightLayout, projectGraph, type GraphProjection } from './projectGraph';
import { containsRichMedia } from './commands';
import { useGraphEdits } from './useGraphEdits';
import type { Concept, DomainGraph, GraphSnapshot, Relation } from './types';
import type { ChangeOperationEdit, ChangeSetDetail, GraphChangeSet, OperationDetail, ReviewDecision,
  SemanticReviewReport } from './changeSetTypes';
import { bulkDecisionRequest, canReviewAll, hasCandidateSnapshot, singleDecisionRequest } from './reviewSnapshot';
import { canUseReviewDetail, selectReviewChangeSet, type ReviewActionContext } from './reviewSelection';
import { projectChangeSet } from './projectChangeSet';
import { ChangeSetReviewPanel } from './ChangeSetReviewPanel';
import { ExplorationAgentPanel } from './ExplorationAgentPanel';
import { activeAgentStatus, type AgentRun, type AgentToolObservation } from './agentTypes';
import { DocumentImportPanel } from './DocumentImportPanel';
import { HistoryPanel } from './HistoryPanel';
import { activeDocumentStatus, type DocumentDetails, type DocumentRun } from './documentTypes';
import { watchTask, type TaskConnection, type TaskSnapshot } from './taskEvents';
import { StudioChat, type StudioOperation } from './StudioChat';
import type { StudioRestoreTarget } from './historyTypes';
import './workspace.css';

interface CreationIntent { title: string; clientRequestId: string }
const creationKey = () => privateStorageKey('v1-graph-create-intent');

function readCreationIntent(): CreationIntent | null {
  try {
    const value = sessionStorage.getItem(creationKey());
    return value ? JSON.parse(value) as CreationIntent : null;
  } catch {
    return null;
  }
}

const primaryStudio = import.meta.env.VITE_STUDIO_PRIMARY === '1';

export function GraphWorkspace({ user, onLogout }: { user?: string; onLogout?: () => void }) {
  const [drawer, setDrawer] = useState<'graphs' | 'properties' | null>(null);
  const graphName = useRef<HTMLInputElement>(null);
  const focusCreation = () => {
    setDrawer('graphs');
    requestAnimationFrame(() => graphName.current?.focus());
  };
  const { fitView } = useReactFlow();
  const [graphs, setGraphs] = useState<DomainGraph[]>([]);
  const [graphId, setGraphId] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [studioHistory, setStudioHistory] = useState<{ graphId: string; target: StudioRestoreTarget } | null>(null);
  const historyTarget = studioHistory?.graphId === graphId ? studioHistory?.target : undefined;
  const [changingGraph, setChangingGraph] = useState(false);
  const [graphAction, setGraphAction] = useState<{ graph: DomainGraph; recycle: boolean } | null>(null);
  const [graphTitle, setGraphTitle] = useState('');
  const [actionError, setActionError] = useState('');
  const submittingGraph = useRef(false);
  const graphDialog = useRef<HTMLDialogElement>(null);
  const renameInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (graphAction) {
      graphDialog.current?.showModal();
      renameInput.current?.focus();
      renameInput.current?.select();
    }
  }, [graphAction]);
  const graphEditRequest = useRef<{ key: string; id: string } | null>(null);
  const [studioPreview, setStudioPreview] = useState<{ graphId: string; operations: StudioOperation[] } | null>(null);
  const previewStudio = useCallback((id: string, operations: StudioOperation[]) => {
    setStudioPreview({ graphId: id, operations });
  }, []);
  const appliedStudio = useCallback(() => setReloadKey(value => value + 1), []);
  const [loadingList, setLoadingList] = useState(true);
  const [creating, setCreating] = useState(false);
  const [createTitle, setCreateTitle] = useState('');
  const [creationIntent, setCreationIntent] = useState<CreationIntent | null>(readCreationIntent);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [collapsedIds, setCollapsedIds] = useState<ReadonlySet<string>>(new Set());
  const [focusId, setFocusId] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [selectedConceptId, setSelectedConceptId] = useState<string | null>(null);
  const [selectedRelationId, setSelectedRelationId] = useState<string | null>(null);
  const [conceptLabel, setConceptLabel] = useState('');
  const [conceptDefinition, setConceptDefinition] = useState('');
  const [conceptDisambiguation, setConceptDisambiguation] = useState('');
  const [relationLabel, setRelationLabel] = useState('');
  const [relationCategory, setRelationCategory] = useState('OTHER');
  const [relationSource, setRelationSource] = useState('');
  const [relationTarget, setRelationTarget] = useState('');
  const [note, setNote] = useState('');
  const [noteBaseline, setNoteBaseline] = useState('');
  const [noteLoaded, setNoteLoaded] = useState(false);
  const [submittedNote, setSubmittedNote] = useState<{ graphId: string; conceptId: string; content: string } | null>(null);
  const [reviewMode, setReviewMode] = useState(false);
  const [historyMode, setHistoryMode] = useState(false);
  const [historySnapshot, setHistorySnapshot] = useState<GraphSnapshot | null>(null);
  const [historyRevision, setHistoryRevision] = useState<number | null>(null);
  const [changeSets, setChangeSets] = useState<GraphChangeSet[]>([]);
  const [changeSet, setChangeSet] = useState<ChangeSetDetail | null>(null);
  const [reviewDetailLoading, setReviewDetailLoading] = useState(false);
  const [reviewDetailError, setReviewDetailError] = useState<string | null>(null);
  const reviewContext = useRef<ReviewActionContext>({ graphId: null, changeSetId: null,
    requestId: 0, detail: null, phase: 'idle', active: false });
  const graphIdRef = useRef(graphId);
  graphIdRef.current = graphId;
  const decisionInFlight = useRef(false);
  const [selectedOperationId, setSelectedOperationId] = useState<string | null>(null);
  const [reviewReport, setReviewReport] = useState<SemanticReviewReport | null>(null);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [applyUnknown, setApplyUnknown] = useState(false);
  const [exploreQuery, setExploreQuery] = useState('');
  const [agentRun, setAgentRun] = useState<AgentRun | null>(null);
  const [agentObservations, setAgentObservations] = useState<AgentToolObservation[]>([]);
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentConnection, setAgentConnection] = useState<TaskConnection>('connecting');
  const [agentTask, setAgentTask] = useState<TaskSnapshot | null>(null);
  const openedAgentChangeSet = useRef<string | null>(null);
  const [documentOpen, setDocumentOpen] = useState(false);
  const [documentRun, setDocumentRun] = useState<DocumentRun | null>(null);
  const [documentDetails, setDocumentDetails] = useState<DocumentDetails | null>(null);
  const [documentBusy, setDocumentBusy] = useState(false);
  const [documentConnection, setDocumentConnection] = useState<TaskConnection>('connecting');
  const [documentTask, setDocumentTask] = useState<TaskSnapshot | null>(null);
  const openedDocumentChangeSet = useRef<string | null>(null);
  const projectionCache = useRef<GraphProjection | null>(null);
  const cachedLayout = useMemo(() => loadPreviewLayout(graphId), [graphId]);
  const projectionInputCache = useRef<{ concepts: readonly Concept[]; relations: readonly Relation[];
    collapsedIds: ReadonlySet<string>; focusId: string | null; filterIds: ReadonlySet<string> | null } | null>(null);
  const edit = useGraphEdits(graphId, reloadKey);
  const undoEdit = edit.undo;
  const redoEdit = edit.redo;
  const canUndoEdit = edit.canUndo;
  const canRedoEdit = edit.canRedo;
  const snapshot = edit.snapshot;
  const {layoutMemory, scene, historyEdges, showHistory, toggleHistory} = useReviewScene(
    graphId, edit.confirmed, cachedLayout);
  const projectedLayout = useRef(layoutMemory);
  const enqueueEdit = edit.enqueue;
  const snapshotRef = useRef(snapshot);
  const collapsedIdsRef = useRef(collapsedIds);
  snapshotRef.current = snapshot;
  collapsedIdsRef.current = collapsedIds;
  const snapshotConcepts = snapshot?.concepts;

  const closeReviewMode = useCallback(() => {
    const context = reviewContext.current;
    reviewContext.current = { graphId: graphIdRef.current, changeSetId: null,
      requestId: context.requestId + 1, detail: null, phase: 'idle', active: false };
    setChangeSet(null);
    setReviewDetailLoading(false);
    setReviewDetailError(null);
    setReviewMode(false);
  }, []);

  const openReviewMode = useCallback(() => {
    reviewContext.current.active = true;
    setReviewMode(true);
  }, []);

  const reviewActionReady = (targetGraphId: string | null, detail: ChangeSetDetail | null,
    requestId?: number) => canUseReviewDetail(reviewContext.current, graphIdRef.current,
      targetGraphId, detail, requestId);

  const beginReviewLoading = useCallback((targetGraphId: string, id: string | null, token: number) => {
    reviewContext.current = { graphId: targetGraphId, changeSetId: id, requestId: token,
      detail: null, phase: 'loading', active: reviewContext.current.active };
    setChangeSet(null);
    setReviewDetailError(null);
    setReviewDetailLoading(true);
  }, []);

  const refreshList = useCallback(async () => {
    const items = await graphV1Api.list();
    setGraphs(items);
    return items;
  }, []);

  const loadReviewDetail = useCallback(async (targetGraphId: string, id: string, requestId?: number) => {
    if (graphIdRef.current !== targetGraphId) return null;
    const token = requestId ?? reviewContext.current.requestId + 1;
    beginReviewLoading(targetGraphId, id, token);
    try {
      let detail = await graphV1Api.loadChangeSet(targetGraphId, id);
      if (detail.id !== id || detail.graphId !== targetGraphId)
        throw new Error('候选详情身份与当前图谱不一致。');
      if (detail.operations.some(item => item.status !== 'APPLIED' && !hasCandidateSnapshot(item))) {
        detail = await graphV1Api.loadChangeSet(targetGraphId, id);
        if (detail.id !== id || detail.graphId !== targetGraphId)
          throw new Error('候选详情身份与当前图谱不一致。');
      }
      if (token !== reviewContext.current.requestId || graphIdRef.current !== targetGraphId
        || reviewContext.current.changeSetId !== id) return null;
      const incomplete = detail.operations.some(item => item.status !== 'APPLIED' && !hasCandidateSnapshot(item));
      reviewContext.current.detail = incomplete ? null : detail;
      reviewContext.current.phase = incomplete ? 'error' : 'ready';
      if (incomplete)
        setReviewDetailError('候选审批快照不完整，请重新核对。');
      setChangeSet(detail);
      setSelectedOperationId(current => detail.operations.some(item => item.id === current)
        ? current : detail.operations[0]?.id ?? null);
      return detail;
    } catch (reason) {
      if (token === reviewContext.current.requestId && graphIdRef.current === targetGraphId) {
        reviewContext.current.detail = null;
        reviewContext.current.phase = 'error';
        setReviewDetailError(`候选详情读取失败：${getApiErrorMessage(reason)}`);
        setSelectedOperationId(null);
      }
      throw reason;
    } finally {
      if (token === reviewContext.current.requestId && graphIdRef.current === targetGraphId)
        setReviewDetailLoading(false);
    }
  }, [beginReviewLoading]);

  const refreshChangeSets = useCallback(async (targetGraphId: string, selectedId?: string | null) => {
    if (primaryStudio || graphIdRef.current !== targetGraphId) return null;
    const previousId = reviewContext.current.changeSetId;
    const token = reviewContext.current.requestId + 1;
    beginReviewLoading(targetGraphId, selectedId ?? previousId, token);
    try {
      const items = await graphV1Api.listChangeSets(targetGraphId);
      if (token !== reviewContext.current.requestId || graphIdRef.current !== targetGraphId) return null;
      setChangeSets(items);
      const selected = selectReviewChangeSet(items, selectedId, previousId);
      if (!selected) {
        if (selectedId != null) throw new Error('指定的 ChangeSet 不在当前列表中；请稍后重新加载并核对目标。');
        reviewContext.current.changeSetId = null;
        reviewContext.current.phase = 'idle';
        setSelectedOperationId(null);
        setReviewDetailLoading(false);
        return null;
      }
      return await loadReviewDetail(targetGraphId, selected.id, token);
    } catch (reason) {
      if (token === reviewContext.current.requestId && graphIdRef.current === targetGraphId) {
        reviewContext.current.detail = null;
        reviewContext.current.phase = 'error';
        setReviewDetailError(`候选读取失败：${getApiErrorMessage(reason)}`);
        setReviewDetailLoading(false);
      }
      throw reason;
    }
  }, [beginReviewLoading, loadReviewDetail]);

  useEffect(() => {
    closeReviewMode();
    setReviewDetailLoading(false);
    setReviewDetailError(null);
    let active = true;
    graphV1Api.list().then(items => {
      if (!active) return;
      setGraphs(items);
      setGraphId(current => current ?? items[0]?.id ?? null);
    }).catch(reason => {
      if (active) setError(getApiErrorMessage(reason));
    }).finally(() => { if (active) setLoadingList(false); });
    return () => { active = false; };
  }, [closeReviewMode]);

  useEffect(() => {
    setSelectedConceptId(null);
    setSelectedRelationId(null);
    setFocusId(null);
    setSearch('');
    setCollapsedIds(new Set());
    projectionCache.current = null;
    closeReviewMode();
    setHistoryMode(false);
    setHistorySnapshot(null);
    setHistoryRevision(null);
    setChangeSets([]);
    setChangeSet(null);
    setSelectedOperationId(null);
    setReviewReport(null);
    setApplyUnknown(false);
    setAgentRun(null);
    setAgentTask(null);
    setAgentObservations([]);
    openedAgentChangeSet.current = null;
    setDocumentOpen(false);
    setDocumentRun(null);
    setDocumentTask(null);
    setDocumentDetails(null);
    openedDocumentChangeSet.current = null;
  }, [graphId, reloadKey, closeReviewMode]);

  useEffect(() => {
    if (!reviewMode && reviewContext.current.active) closeReviewMode();
  }, [reviewMode, closeReviewMode]);

  useEffect(() => { setExploreQuery(''); }, [graphId]);

  useEffect(() => {
    if (primaryStudio || !graphId) return;
    let active = true;
    graphV1Api.listChangeSets(graphId).then(items => {
      if (active) setChangeSets(items);
    }).catch(reason => { if (active) setError(`候选集读取失败：${getApiErrorMessage(reason)}`); });
    return () => { active = false; };
  }, [graphId, reloadKey]);

  useEffect(() => {
    if (primaryStudio || !graphId) return;
    let active = true;
    graphV1Api.listExplorations(graphId).then(items => {
      if (!active) return;
      const latest = items.find(item => activeAgentStatus(item.status) || item.status === 'WAITING_CLARIFICATION')
        ?? items[0] ?? null;
      setAgentRun(latest);
      if (latest) {
        graphV1Api.explorationObservations(graphId, latest.id)
          .then(value => { if (active) setAgentObservations(value); }).catch(() => undefined);
        graphV1Api.taskSnapshot(graphId, latest.id)
          .then(value => { if (active) setAgentTask(value); }).catch(() => undefined);
      }
    }).catch(reason => { if (active) setError(`探索任务读取失败：${getApiErrorMessage(reason)}`); });
    return () => { active = false; };
  }, [graphId, reloadKey]);

  useEffect(() => {
    if (primaryStudio || !graphId) return;
    let active = true;
    graphV1Api.listDocuments(graphId).then(items => {
      if (!active) return;
      const latest = items.find(item => activeDocumentStatus(item.status))
        ?? items[0] ?? null;
      setDocumentRun(latest);
      if (latest) {
        graphV1Api.loadDocument(graphId, latest.id)
          .then(value => { if (active) setDocumentDetails(value); }).catch(() => undefined);
        graphV1Api.taskSnapshot(graphId, latest.id)
          .then(value => { if (active) setDocumentTask(value); }).catch(() => undefined);
      }
    }).catch(reason => { if (active) setError(`文档任务读取失败：${getApiErrorMessage(reason)}`); });
    return () => { active = false; };
  }, [graphId, reloadKey]);

  const activeAgentRunId = agentRun?.id ?? null;
  const activeAgentRunStatus = agentRun?.status ?? null;
  const agentRetrying = agentTask?.runId === activeAgentRunId
    && ['QUEUED', 'RUNNING', 'RETRY_WAIT'].includes(agentTask.status);
  const watchAgent = !!activeAgentRunStatus && (activeAgentStatus(activeAgentRunStatus)
    || activeAgentRunStatus === 'WAITING_CLARIFICATION' || agentRetrying);
  useEffect(() => {
    if (!graphId || !activeAgentRunId || !watchAgent) return;
    let active = true; let timer = 0;
    const stop = watchTask(graphId, activeAgentRunId, signal => {
      if (!active) return;
      if ('status' in signal) setAgentTask(signal);
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void Promise.all([graphV1Api.loadExploration(graphId, activeAgentRunId),
          graphV1Api.explorationObservations(graphId, activeAgentRunId),
          graphV1Api.taskSnapshot(graphId, activeAgentRunId)])
          .then(([run, observations, task]) => { if (active) {
            setAgentRun(run); setAgentObservations(observations); setAgentTask(task);
          } }).catch(() => undefined);
      }, 100);
    }, value => { if (active) setAgentConnection(value); });
    return () => { active = false; window.clearTimeout(timer); stop(); };
  }, [graphId, activeAgentRunId, watchAgent]);
  useEffect(() => {
    if (!graphId || !activeAgentRunId || !activeAgentRunStatus
      || !watchAgent || agentConnection === 'connected') return;
    let active = true;
    let timer = 0;
    const poll = async () => {
      try {
        const latest = await graphV1Api.loadExploration(graphId, activeAgentRunId);
        if (!active) return;
        setAgentRun(latest);
        setAgentObservations(await graphV1Api.explorationObservations(graphId, latest.id));
        if (active && (activeAgentStatus(latest.status) || agentRetrying)) timer = window.setTimeout(poll, 2_000);
      } catch (reason) {
        if (active) setError(`探索状态读取失败：${getApiErrorMessage(reason)}`);
      }
    };
    timer = window.setTimeout(poll, 350);
    return () => { active = false; window.clearTimeout(timer); };
  }, [graphId, activeAgentRunId, activeAgentRunStatus, agentConnection, watchAgent, agentRetrying]);

  const activeDocumentRunId = documentRun?.id ?? null;
  const activeDocumentRunStatus = documentRun?.status ?? null;
  const documentRetrying = documentTask?.runId === activeDocumentRunId
    && ['QUEUED', 'RUNNING', 'RETRY_WAIT'].includes(documentTask.status);
  const watchDocument = !!activeDocumentRunStatus
    && (activeDocumentStatus(activeDocumentRunStatus) || documentRetrying);
  useEffect(() => {
    if (!graphId || !activeDocumentRunId || !watchDocument) return;
    let active = true; let timer = 0;
    const stop = watchTask(graphId, activeDocumentRunId, signal => {
      if (!active) return;
      if ('status' in signal) setDocumentTask(signal);
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        void Promise.all([graphV1Api.listDocuments(graphId), graphV1Api.taskSnapshot(graphId, activeDocumentRunId)])
          .then(([items, task]) => { if (active) {
            setDocumentRun(items.find(item => item.id === activeDocumentRunId) ?? null); setDocumentTask(task);
          } }).catch(() => undefined);
      }, 100);
    }, value => { if (active) setDocumentConnection(value); });
    return () => { active = false; window.clearTimeout(timer); stop(); };
  }, [graphId, activeDocumentRunId, watchDocument]);
  useEffect(() => {
    if (!graphId || !activeDocumentRunId || !activeDocumentRunStatus
      || activeDocumentStatus(activeDocumentRunStatus)) return;
    let active = true;
    graphV1Api.loadDocument(graphId, activeDocumentRunId)
      .then(details => { if (active) setDocumentDetails(details); })
      .catch(reason => { if (active) setError(`文档片段读取失败：${getApiErrorMessage(reason)}`); });
    return () => { active = false; };
  }, [graphId, activeDocumentRunId, activeDocumentRunStatus]);
  useEffect(() => {
    if (!graphId || !activeDocumentRunId || !activeDocumentRunStatus
      || !watchDocument || documentConnection === 'connected') return;
    let active = true; let timer = 0;
    const poll = async () => {
      try {
        const latest = (await graphV1Api.listDocuments(graphId)).find(item => item.id === activeDocumentRunId);
        if (!active || !latest) return;
        setDocumentRun(latest);
        if (active && (activeDocumentStatus(latest.status) || documentRetrying)) timer = window.setTimeout(poll, 2_000);
      } catch (reason) { if (active) setError(`文档状态读取失败：${getApiErrorMessage(reason)}`); }
    };
    timer = window.setTimeout(poll, 400);
    return () => { active = false; window.clearTimeout(timer); };
  }, [graphId, activeDocumentRunId, activeDocumentRunStatus, documentConnection,
    watchDocument, documentRetrying]);

  useEffect(() => {
    if (!graphId || agentRun?.status !== 'CANDIDATES_READY' || !agentRun.changeSetId
      || openedAgentChangeSet.current === agentRun.changeSetId) return;
    openedAgentChangeSet.current = agentRun.changeSetId;
    setReviewBusy(true);
    refreshChangeSets(graphId, agentRun.changeSetId).then(selected => {
      if (graphIdRef.current !== graphId || reviewContext.current.changeSetId !== agentRun.changeSetId) return;
      if (!selected || selected.status === 'APPLIED' || selected.status === 'REJECTED') {
        closeReviewMode();
        if (selected?.status === 'APPLIED') setNotice('探索候选已经应用到正式图谱。');
        return;
      }
      openReviewMode();
      setSelectedOperationId(selected.operations[0]?.id ?? null);
      setNotice('探索已完成。候选仅供审核，尚未写入正式知识。');
    }).catch(reason => setError(`候选集读取失败：${getApiErrorMessage(reason)}`))
      .finally(() => setReviewBusy(false));
  }, [graphId, agentRun, refreshChangeSets, closeReviewMode, openReviewMode]);

  useEffect(() => {
    if (!graphId || documentRun?.status !== 'CANDIDATES_READY' || !documentRun.changeSetId
      || openedDocumentChangeSet.current === documentRun.changeSetId) return;
    openedDocumentChangeSet.current = documentRun.changeSetId;
    setReviewBusy(true);
    refreshChangeSets(graphId, documentRun.changeSetId).then(selected => {
      if (graphIdRef.current !== graphId || reviewContext.current.changeSetId !== documentRun.changeSetId) return;
      if (!selected || selected.status === 'APPLIED' || selected.status === 'REJECTED') return;
      openReviewMode(); setDocumentOpen(false);
      setSelectedOperationId(selected.operations[0]?.id ?? null);
      setNotice(documentRun.failedChunks > 0
        ? `文档候选已生成，但 ${documentRun.failedChunks} 个片段失败；审核前请查看任务详情。`
        : '文档结构化完成。候选尚未写入正式知识。');
    }).catch(reason => setError(`文档候选读取失败：${getApiErrorMessage(reason)}`))
      .finally(() => setReviewBusy(false));
  }, [graphId, documentRun, refreshChangeSets, openReviewMode]);

  const filterConceptIds = useMemo(() => {
    const term = search.trim().toLocaleLowerCase();
    if (!term || !snapshotConcepts) return null;
    return new Set(snapshotConcepts.filter(concept =>
      concept.label.toLocaleLowerCase().includes(term)
      || concept.definition?.toLocaleLowerCase().includes(term)).map(concept => concept.id));
  }, [search, snapshotConcepts]);

  const selectedConcept = snapshot?.concepts.find(concept => concept.id === selectedConceptId);
  const selectedRelation = snapshot?.relations.find(relation => relation.id === selectedRelationId);
  const selectedConceptConfirmed = !!edit.confirmed?.concepts.some(concept => concept.id === selectedConceptId);
  const dirtyProperties = !!(selectedConcept && (conceptLabel !== selectedConcept.label ||
    conceptDefinition !== (selectedConcept.definition ?? '') ||
    conceptDisambiguation !== (selectedConcept.disambiguation ?? ''))) ||
    !!(selectedRelation && (relationLabel !== selectedRelation.label || relationCategory !== selectedRelation.category ||
      relationSource !== selectedRelation.sourceConceptId || relationTarget !== selectedRelation.targetConceptId));
  const navigateGraph = (nextId: string | null) => {
    if (dirtyProperties && !window.confirm('属性编辑尚未保存。确定离开当前图谱吗？')) return;
    closeReviewMode();
    graphIdRef.current = nextId;
    setGraphId(nextId);
  };

  useEffect(() => {
    const beforeUnload = (event: BeforeUnloadEvent) => {
      let noteDraft = false;
      try {
        noteDraft = !!(graphId && selectedConceptId &&
          localStorage.getItem(privateStorageKey(`v1-note-draft-${graphId}-${selectedConceptId}`)));
      } catch { noteDraft = true; }
      if (!dirtyProperties && !edit.pending.length && !noteDraft) return;
      event.preventDefault();
    };
    window.addEventListener('beforeunload', beforeUnload);
    return () => window.removeEventListener('beforeunload', beforeUnload);
  }, [dirtyProperties, edit.pending.length, graphId, selectedConceptId]);

  useEffect(() => {
    setConceptLabel(selectedConcept?.label ?? '');
    setConceptDefinition(selectedConcept?.definition ?? '');
    setConceptDisambiguation(selectedConcept?.disambiguation ?? '');
  }, [selectedConceptId, graphId, selectedConcept]);
  useEffect(() => {
    setRelationLabel(selectedRelation?.label ?? '');
    setRelationCategory(selectedRelation?.category ?? 'OTHER');
    setRelationSource(selectedRelation?.sourceConceptId ?? '');
    setRelationTarget(selectedRelation?.targetConceptId ?? '');
  }, [selectedRelationId, graphId, selectedRelation]);

  useEffect(() => {
    const currentGraph = graphId, currentConcept = selectedConceptId;
    setNoteLoaded(false); setNote(''); setNoteBaseline('');
    if (!currentGraph || !currentConcept || !selectedConcept || !selectedConceptConfirmed) return;
    let active = true;
    graphV1Api.getAnnotation(currentGraph, currentConcept).then(content => {
      if (!active) return;
      const key = privateStorageKey(`v1-note-draft-${currentGraph}-${currentConcept}`);
      setNoteBaseline(content);
      setNote(localStorage.getItem(key) ?? content); setNoteLoaded(true);
    }).catch(reason => { if (active) setError(`笔记读取失败：${getApiErrorMessage(reason)}`); });
    return () => { active = false; };
  }, [graphId, selectedConceptId, reloadKey, selectedConcept, selectedConceptConfirmed]);

  useEffect(() => {
    if (!submittedNote || edit.status !== 'saved' || !edit.confirmed ||
        edit.confirmed.graph.id !== submittedNote.graphId || edit.pending.length) return;
    const key = privateStorageKey(`v1-note-draft-${submittedNote.graphId}-${submittedNote.conceptId}`);
    try {
      if (localStorage.getItem(key) === submittedNote.content) localStorage.removeItem(key);
    } catch {
      setError('笔记已提交，但本地草稿清理失败；请检查浏览器存储。');
      return;
    }
    if (selectedConceptId === submittedNote.conceptId) setNoteBaseline(submittedNote.content);
    setSubmittedNote(null);
  }, [submittedNote, edit.status, edit.confirmed, edit.pending.length, selectedConceptId]);

  const toggleCollapse = useCallback((id: string) => {
    const currentSnapshot = snapshotRef.current;
    if (!currentSnapshot) return;
    const next = new Set(collapsedIdsRef.current);
    if (next.has(id)) {
      next.delete(id);
    } else {
      next.add(id);
      if (projectGraph(currentSnapshot, { collapsedConceptIds: next }).blockedCollapseIds.includes(id)) {
        setNotice('该分支包含有向环或共享节点，暂不能安全折叠。知识内容未改变。');
        return;
      }
    }
    setNotice(null);
    setCollapsedIds(next);
  }, []);
  const selectProjectedRelation = useCallback((id: string) => {
    setSelectedRelationId(id); setSelectedConceptId(null);
  }, []);

  const projection = useMemo(() => {
    if (!snapshot) { projectionCache.current = null; projectionInputCache.current = null; return null; }
    const previous = projectionCache.current;
    const priorInput = projectionInputCache.current;
    if (projectedLayout.current === layoutMemory && previous && priorInput && priorInput.concepts === snapshot.concepts
      && priorInput.relations === snapshot.relations && priorInput.collapsedIds === collapsedIds
      && priorInput.focusId === focusId && priorInput.filterIds === filterConceptIds) {
      const saved = new Map(snapshot.positions.map(position => [position.conceptId, position]));
      const next = { ...previous, nodes: previous.nodes.map(node => {
        const position = saved.get(node.id);
        return position && (position.x !== node.position.x || position.y !== node.position.y)
          ? { ...node, position: { x: position.x, y: position.y } } : node;
      }) };
      projectionCache.current = next;
      return next;
    }
    projectedLayout.current = layoutMemory;
    const next = projectGraph(snapshot, {
      collapsedConceptIds: collapsedIds, focusConceptId: focusId, filterConceptIds, editable: edit.writer,
      onToggleCollapse: toggleCollapse,
      onSelectRelation: selectProjectedRelation,
      priorPositions: layoutMemory,
    });
    for (const node of next.nodes) layoutMemory.set(node.id, node.position);
    if (previous) {
      const priorNodes = new Map(previous.nodes.map(node => [node.id, node]));
      const priorEdges = new Map(previous.edges.map(edge => [edge.id, edge]));
      next.nodes = next.nodes.map(node => {
        const prior = priorNodes.get(node.id);
        return prior && prior.position.x === node.position.x && prior.position.y === node.position.y
          && prior.data.label === node.data.label && prior.data.collapsed === node.data.collapsed
          && prior.data.childCount === node.data.childCount && prior.data.hasChildren === node.data.hasChildren
          && prior.data.readOnly === node.data.readOnly
          && prior.data.onToggleCollapse === node.data.onToggleCollapse ? prior : node;
      });
      next.edges = next.edges.map(edge => {
        const prior = priorEdges.get(edge.id);
        return prior && prior.source === edge.source && prior.target === edge.target
          && prior.label === edge.label && prior.data?.label === edge.data?.label
          && prior.data?.color === edge.data?.color
          && prior.data?.onSelect === edge.data?.onSelect ? prior : edge;
      });
    }
    projectionCache.current = next;
    projectionInputCache.current = { concepts: snapshot.concepts, relations: snapshot.relations,
      collapsedIds, focusId, filterIds: filterConceptIds };
    return next;
  }, [snapshot, collapsedIds, focusId, filterConceptIds, edit.writer, toggleCollapse, selectProjectedRelation, layoutMemory]);

  const displayedProjection = useMemo(() => snapshot && projection
    ? projectChangeSet(snapshot, projection, reviewMode ? changeSet : null) : null,
  [snapshot, projection, reviewMode, changeSet]);
  const historicProjection = useMemo(() => historyMode && historySnapshot
    ? projectGraph(historySnapshot, { editable: false }) : null, [historyMode, historySnapshot]);
  const previewHistory = useCallback((value: GraphSnapshot | null, revision: number | null) => {
    setHistorySnapshot(value); setHistoryRevision(revision);
  }, []);

  useEffect(() => {
    if (!snapshot?.concepts.length) return;
    const frame = requestAnimationFrame(() => fitView({ duration: 250, padding: 0.18 }));
    return () => cancelAnimationFrame(frame);
  }, [snapshot?.graph.id, snapshot?.concepts.length, fitView]);
  useEffect(() => {
    if (historyRevision === null) return;
    const frame = requestAnimationFrame(() => fitView({ duration: 250, padding: .18 }));
    return () => cancelAnimationFrame(frame);
  }, [historyRevision, fitView]);

  const candidateNodeCount = displayedProjection?.candidateNodeIds.size ?? 0;
  const candidateEdgeCount = displayedProjection?.candidateEdgeIds.size ?? 0;
  useEffect(() => {
    if (!reviewMode || !displayedProjection || (!candidateNodeCount && !candidateEdgeCount)) return;
    const frame = requestAnimationFrame(() => fitView({ nodes: displayedProjection.nodes,
      duration: 250, padding: 0.22 }));
    return () => cancelAnimationFrame(frame);
  }, [reviewMode, changeSet?.id, candidateNodeCount, candidateEdgeCount, displayedProjection, fitView]);

  const createGraph = async () => {
    const title = creationIntent?.title ?? createTitle.trim();
    if (!title || creating) return;
    const intent = creationIntent ?? { title, clientRequestId: crypto.randomUUID() };
    if (!creationIntent) {
      try { sessionStorage.setItem(creationKey(), JSON.stringify(intent)); }
      catch {
        setError('无法保存图谱创建意图；请检查浏览器存储后重试。');
        return;
      }
      setCreationIntent(intent);
    }
    setCreating(true);
    setError(null);
    let created: GraphSnapshot;
    try {
      created = await graphV1Api.create(intent.title, intent.clientRequestId);
    } catch (reason) {
      setError(`创建结果未确认，画布未切换；请使用同一请求重试。 ${getApiErrorMessage(reason)}`);
      setCreating(false);
      return;
    }
    try { sessionStorage.removeItem(creationKey()); }
    catch { setError('图谱已创建，但本地创建记录无法清理；请检查浏览器存储。'); }
    setCreationIntent(null);
    setCreateTitle('');
    closeReviewMode();
    graphIdRef.current = created.graph.id;
    setDrawer(null);
    setGraphId(created.graph.id);
    setReloadKey(value => value + 1);
    setNotice('图谱已创建。');
    try {
      await refreshList();
    } catch (reason) {
      setError(`图谱已创建，但列表刷新失败：${getApiErrorMessage(reason)}`);
    } finally {
      setCreating(false);
    }
  };

  const createConcept = () => {
    if (!snapshot) return;
    const concept: Concept = { id: crypto.randomUUID(), label: `新概念 ${snapshot.concepts.length + 1}`,
      definition: '', disambiguation: '', entityVersion: 0 };
    if (edit.enqueue({ kind: 'createConcept', concept })) {
      setSelectedConceptId(concept.id); setSelectedRelationId(null);
    }
  };
  const openGraphAction = (graph: DomainGraph, recycle: boolean) => {
    if (changingGraph) return;
    setGraphAction({ graph, recycle });
    setGraphTitle(graph.title);
    setActionError('');
  };
  const activeAction = graphAction?.graph.id === graphId;
  const graphBlocked = activeAction && (
    dirtyProperties ? '请先保存或取消属性修改。' :
    edit.status === 'readonly' ? '当前图谱在其他标签页编辑，请前往该标签页操作。' :
    !snapshot || snapshot.graph.id !== graphId || !edit.writer || edit.status !== 'saved' || edit.pending.length
      ? '请等待图谱保存完成后再操作。' : '');
  const changeGraph = async () => {
    if (!graphAction || graphBlocked || changingGraph || submittingGraph.current) return;
    const { graph, recycle } = graphAction;
    const title = recycle ? null : graphTitle.trim();
    if (!recycle && (!title || title === graph.title)) return;
    const key = JSON.stringify([graph.id, title, graph.title]);
    if (graphEditRequest.current?.key !== key) graphEditRequest.current = { key, id: crypto.randomUUID() };
    submittingGraph.current = true;
    setChangingGraph(true);
    setActionError('');
    setError(null);
    try {
      if (title) {
        const updated = await graphV1Api.rename(graph.id, title, graph.title, graphEditRequest.current.id);
        setGraphs(items => items.map(item => item.id === graph.id ? updated : item));
        if (graphIdRef.current === graph.id) setReloadKey(value => value + 1);
        setNotice('图谱已重命名。');
      } else {
        await graphV1Api.recycle(graph.id, graphEditRequest.current.id);
        const others = graphs.filter(item => item.id !== graph.id);
        setGraphs(others);
        if (graphIdRef.current === graph.id) {
          navigateGraph(others[0]?.id ?? null);
          if (!others.length) setDrawer('graphs');
        }
        setNotice('图谱已移入回收站。');
      }
      graphEditRequest.current = null;
      setGraphAction(null);
    } catch (reason) {
      setActionError(getApiErrorMessage(reason));
      if (isApiConflict(reason)) refreshList().catch(() => {});
    } finally {
      submittingGraph.current = false;
      setChangingGraph(false);
    }
  };
  const saveConcept = () => {
    if (!selectedConcept || !conceptLabel.trim()) return;
    edit.enqueue({ kind: 'updateConcept', concept: { ...selectedConcept, label: conceptLabel.trim(),
      definition: conceptDefinition, disambiguation: conceptDisambiguation } });
  };
  const connect = useCallback((connection: Connection) => {
    if (!snapshot || !connection.source || !connection.target) return;
    const relation: Relation = { id: crypto.randomUUID(), sourceConceptId: connection.source,
      targetConceptId: connection.target, label: '', category: 'OTHER', entityVersion: 0 };
    if (enqueueEdit({ kind: 'createRelation', relation })) {
      setSelectedRelationId(relation.id); setSelectedConceptId(null);
    }
  }, [snapshot, enqueueEdit]);
  const saveRelation = () => {
    if (!selectedRelation || !relationSource || !relationTarget) return;
    edit.enqueue({ kind: 'updateRelation', relation: { ...selectedRelation, label: relationLabel,
      category: relationCategory, sourceConceptId: relationSource, targetConceptId: relationTarget } });
  };
  const saveNote = () => {
    if (!graphId || !selectedConceptId || !noteLoaded) return;
    if (containsRichMedia(noteBaseline) && !containsRichMedia(note)) {
      setError('该笔记包含图片或附件，当前编辑器未保留媒体内容；请勿直接保存，使用“清空笔记”可明确删除。');
      return;
    }
    if (edit.enqueue({ kind: 'updateAnnotation', conceptId: selectedConceptId, content: note }))
      setSubmittedNote({ graphId, conceptId: selectedConceptId, content: note });
  };

  const explorationIntentKey = (targetGraph: string) =>
    privateStorageKey(`v1-agent-start-${targetGraph}`);
  const startExploration = async (concept?: Concept) => {
    if (!graphId || !snapshot) return;
    const query = (concept?.label ?? exploreQuery).trim();
    if (!query) { setError('请输入要探索的概念。'); return; }
    const key = explorationIntentKey(graphId);
    type Intent = { clientRequestId: string; entryPoint: 'NEW_CONCEPT' | 'EXPAND_CONCEPT';
      query: string; conceptId: string | null };
    let intent: Intent;
    try {
      const stored = sessionStorage.getItem(key);
      intent = stored ? JSON.parse(stored) as Intent : { clientRequestId: crypto.randomUUID(),
        entryPoint: concept ? 'EXPAND_CONCEPT' : 'NEW_CONCEPT', query, conceptId: concept?.id ?? null };
      if (stored && (intent.query !== query || intent.conceptId !== (concept?.id ?? null))) {
        setError('上一探索创建结果尚未确认，请先用原关键词重试核对，避免重复任务。'); return;
      }
      sessionStorage.setItem(key, JSON.stringify(intent));
    } catch { setError('无法持久化探索请求身份；为避免重复任务，本次没有发送。'); return; }
    setAgentBusy(true); setError(null);
    try {
      const run = await graphV1Api.startExploration(graphId, intent);
      sessionStorage.removeItem(key);
      setAgentRun(run); setAgentObservations([]);
      setNotice(concept ? `正在围绕“${concept.label}”继续探索。` : `正在探索“${query}”。`);
    } catch (reason) {
      setError(`探索任务创建结果未确认；请求身份已保留，请用同一关键词重试。 ${getApiErrorMessage(reason)}`);
    } finally { setAgentBusy(false); }
  };

  const refreshAgent = async (run: AgentRun) => {
    if (!graphId) return;
    setAgentRun(run);
    setAgentObservations(await graphV1Api.explorationObservations(graphId, run.id));
  };
  const cancelAgent = async () => {
    if (!graphId || !agentRun) return;
    setAgentBusy(true);
    try { await refreshAgent(await graphV1Api.cancelExploration(graphId, agentRun.id)); }
    catch (reason) { setError(`取消失败：${getApiErrorMessage(reason)}`); }
    finally { setAgentBusy(false); }
  };
  const retryAgent = async () => {
    if (!graphId || !agentRun) return;
    setAgentBusy(true); setError(null); openedAgentChangeSet.current = null;
    try { await refreshAgent(await graphV1Api.retryExploration(graphId, agentRun.id)); }
    catch (reason) { setError(`重试失败：${getApiErrorMessage(reason)}`); }
    finally { setAgentBusy(false); }
  };
  const clarifyAgent = async (choice: string, freeText: string) => {
    if (!graphId || !agentRun) return;
    setAgentBusy(true); setError(null);
    try { await refreshAgent(await graphV1Api.clarifyExploration(graphId, agentRun.id, choice, freeText)); }
    catch (reason) { setError(`概念确认失败：${getApiErrorMessage(reason)}`); }
    finally { setAgentBusy(false); }
  };

  const documentIntentKey = (targetGraph: string) => privateStorageKey(`v1-document-start-${targetGraph}`);
  type DocumentIntent = { clientRequestId: string; kind: 'file' | 'text'; name: string; size: number; format?: 'TXT' | 'MARKDOWN' };
  const documentIntent = (kind: 'file' | 'text', name: string, size: number, format?: 'TXT' | 'MARKDOWN') => {
    if (!graphId) return null;
    const key = documentIntentKey(graphId);
    try {
      const stored = sessionStorage.getItem(key);
      const intent = stored ? JSON.parse(stored) as DocumentIntent
        : { clientRequestId: crypto.randomUUID(), kind, name, size, format };
      if (intent.kind !== kind || intent.name !== name || intent.size !== size || intent.format !== format) {
        setError('上一文档创建结果尚未确认，请重新选择完全相同的文档进行核对。'); return null;
      }
      sessionStorage.setItem(key, JSON.stringify(intent)); return intent;
    } catch { setError('无法保存文档请求身份；为避免重复任务，本次没有发送。'); return null; }
  };
  const acceptDocumentRun = async (run: DocumentRun) => {
    if (!graphId) return;
    try { sessionStorage.removeItem(documentIntentKey(graphId)); } catch { /* server identity remains durable */ }
    setDocumentRun(run); setDocumentDetails(null); setDocumentOpen(true);
    setNotice('文档已安全接收，正在执行结构化流程。');
  };
  const uploadDocument = async (file: File) => {
    if (!graphId) return;
    const intent = documentIntent('file', file.name, file.size); if (!intent) return;
    setDocumentBusy(true); setError(null);
    try { await acceptDocumentRun(await graphV1Api.uploadDocument(graphId, intent.clientRequestId, file)); }
    catch (reason) { setError(`上传结果未确认；请选择同一文件重试。 ${getApiErrorMessage(reason)}`); }
    finally { setDocumentBusy(false); }
  };
  const pasteDocument = async (title: string, format: 'TXT' | 'MARKDOWN', content: string) => {
    if (!graphId) return;
    const intent = documentIntent('text', title, content.length, format); if (!intent) return;
    setDocumentBusy(true); setError(null);
    try { await acceptDocumentRun(await graphV1Api.importDocumentText(graphId,
      { clientRequestId: intent.clientRequestId, title, format, content })); }
    catch (reason) { setError(`文档创建结果未确认；请保留原文并重试。 ${getApiErrorMessage(reason)}`); }
    finally { setDocumentBusy(false); }
  };
  const refreshDocument = async (run: DocumentRun) => {
    if (!graphId) return;
    setDocumentRun(run); setDocumentDetails(await graphV1Api.loadDocument(graphId, run.id));
  };
  const cancelDocument = async () => {
    if (!graphId || !documentRun) return;
    setDocumentBusy(true);
    try { await refreshDocument(await graphV1Api.cancelDocument(graphId, documentRun.id)); }
    catch (reason) { setError(`文档取消失败：${getApiErrorMessage(reason)}`); }
    finally { setDocumentBusy(false); }
  };
  const retryDocument = async () => {
    if (!graphId || !documentRun) return;
    setDocumentBusy(true); setError(null); openedDocumentChangeSet.current = null;
    try { await refreshDocument(await graphV1Api.retryDocument(graphId, documentRun.id)); }
    catch (reason) { setError(`文档重试失败：${getApiErrorMessage(reason)}`); }
    finally { setDocumentBusy(false); }
  };
  const openDocumentReview = () => {
    if (!graphId || !documentRun?.changeSetId) return;
    refreshChangeSets(graphId, documentRun.changeSetId).then(selected => {
      if (!selected || graphIdRef.current !== graphId || selected.id !== documentRun.changeSetId) return;
      openReviewMode(); setDocumentOpen(false); setSelectedOperationId(selected.operations[0]?.id ?? null);
    }).catch(reason => setError(getApiErrorMessage(reason)));
  };

  const openReview = async () => {
    if (!graphId) return;
    setReviewBusy(true); setError(null);
    openReviewMode();
    try {
      const selected = await refreshChangeSets(graphId);
      if (!selected) setNotice('当前图谱没有候选 ChangeSet。');
      else {
        const key = privateStorageKey(`v1-changeset-apply-${graphId}-${selected.id}`);
        setApplyUnknown(!!sessionStorage.getItem(key));
      }
    } catch (reason) { setError(`候选集读取失败：${getApiErrorMessage(reason)}`); }
    finally { setReviewBusy(false); }
  };

  const selectChangeSet = (id: string) => {
    if (!graphId || reviewBusy || decisionInFlight.current) return;
    setReviewReport(null);
    setError(null);
    setSelectedOperationId(null);
    if (!id) {
      reviewContext.current = { graphId, changeSetId: null, requestId: reviewContext.current.requestId + 1,
        detail: null, phase: 'idle', active: reviewContext.current.active };
      setChangeSet(null);
      setReviewDetailLoading(false);
      return;
    }
    const request = loadReviewDetail(graphId, id);
    const token = reviewContext.current.requestId;
    void request.catch(reason => {
      if (reviewContext.current.requestId === token && graphIdRef.current === graphId
        && reviewContext.current.changeSetId === id)
        setError(`候选详情读取失败：${getApiErrorMessage(reason)}`);
    });
    try { setApplyUnknown(!!sessionStorage.getItem(privateStorageKey(`v1-changeset-apply-${graphId}-${id}`))); }
    catch { setApplyUnknown(true); }
  };

  const refreshAfterConflict = async (targetGraphId: string, changeSetId: string) => {
    if (graphIdRef.current !== targetGraphId || reviewContext.current.changeSetId !== changeSetId) return;
    reviewContext.current = { ...reviewContext.current, requestId: reviewContext.current.requestId + 1,
      detail: null, phase: 'loading' };
    setChangeSet(null);
    setReviewDetailLoading(true);
    setError('候选内容或审核状态已发生变化，请重新审阅后再操作。');
    try { await refreshChangeSets(targetGraphId, changeSetId); }
    catch (reason) {
      if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === changeSetId)
        setError(`候选内容或审核状态已发生变化，请重新审阅后再操作。详情刷新失败：${getApiErrorMessage(reason)}`);
    }
  };

  const pauseUnknownReview = (targetGraphId: string, changeSetId: string) => {
    if (graphIdRef.current !== targetGraphId || reviewContext.current.changeSetId !== changeSetId) return;
    reviewContext.current.detail = null;
    reviewContext.current.phase = 'error';
    setChangeSet(null);
    setReviewDetailError('审核提交结果暂时无法确认，请先重新加载候选状态。');
  };

  const decideChange = async (operation: OperationDetail, decision: ReviewDecision, rationale?: string) => {
    if (!reviewActionReady(graphId, changeSet) || !graphId || !changeSet || reviewDetailLoading
      || reviewDetailError || reviewBusy || decisionInFlight.current) return;
    const current = changeSet.operations.find(item => item.id === operation.id);
    if (!current || current !== operation || current.status === 'APPLIED' || !hasCandidateSnapshot(current)) {
      setError('候选审批快照不完整，请重新读取详情。');
      void refreshChangeSets(graphId, changeSet.id).catch(() => {});
      return;
    }
    const targetGraphId = graphId;
    const targetChangeSetId = changeSet.id;
    const token = reviewContext.current.requestId;
    decisionInFlight.current = true;
    setReviewBusy(true); setError(null);
    try {
      try {
        await graphV1Api.decideChange(targetGraphId, targetChangeSetId, current.id,
          singleDecisionRequest(current, decision, rationale));
      } catch (reason) {
        if (!reviewActionReady(targetGraphId, changeSet, token)) return;
        if (isApiConflict(reason)) await refreshAfterConflict(targetGraphId, targetChangeSetId);
        else if (isApiResultUnknown(reason)) {
          pauseUnknownReview(targetGraphId, targetChangeSetId);
          setError(`审核提交结果暂时无法确认，请先重新加载候选状态，不要重复提交。 ${getApiErrorMessage(reason)}`);
        } else setError(`审核决定保存失败：${getApiErrorMessage(reason)}`);
        return;
      }
      if (!reviewActionReady(targetGraphId, changeSet, token)) return;
      try {
        await refreshChangeSets(targetGraphId, targetChangeSetId);
        if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === targetChangeSetId)
          setNotice('审核决定已保存。');
      } catch (reason) {
        if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === targetChangeSetId)
          setError(`审核已提交成功，但详情刷新失败，请重新加载。 ${getApiErrorMessage(reason)}`);
      }
    } finally { decisionInFlight.current = false; setReviewBusy(false); }
  };
  const decideAllChanges = async (decision: ReviewDecision) => {
    if (!reviewActionReady(graphId, changeSet) || !graphId || !changeSet || reviewDetailLoading
      || reviewDetailError || reviewBusy || decisionInFlight.current) return;
    if (!canReviewAll(changeSet)) {
      setError('批量审核快照不完整，请重新读取详情。');
      void refreshChangeSets(graphId, changeSet.id).catch(() => {});
      return;
    }
    const targetGraphId = graphId;
    const targetChangeSetId = changeSet.id;
    const hasConflict = decision === 'APPROVED' && changeSet.operations.some(item =>
      item.status !== 'APPLIED' && item.reviewerConflict);
    const rationale = hasConflict ? window.prompt('候选含语义冲突。请输入人工确认依据：') : undefined;
    if (hasConflict && !rationale?.trim()) return;
    if (!reviewActionReady(targetGraphId, changeSet)) return;
    const request = bulkDecisionRequest(changeSet, decision, rationale ?? undefined);
    const token = reviewContext.current.requestId;
    decisionInFlight.current = true;
    setReviewBusy(true); setError(null);
    try {
      try {
        await graphV1Api.decideAllChanges(targetGraphId, targetChangeSetId, request);
      } catch (reason) {
        if (!reviewActionReady(targetGraphId, changeSet, token)) return;
        if (isApiConflict(reason)) await refreshAfterConflict(targetGraphId, targetChangeSetId);
        else if (isApiResultUnknown(reason)) {
          pauseUnknownReview(targetGraphId, targetChangeSetId);
          setError(`批量审核提交结果暂时无法确认，请先重新加载候选状态，不要重复提交。 ${getApiErrorMessage(reason)}`);
        } else setError(`批量审核保存失败：${getApiErrorMessage(reason)}`);
        return;
      }
      if (!reviewActionReady(targetGraphId, changeSet, token)) return;
      try {
        await refreshChangeSets(targetGraphId, targetChangeSetId);
        if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === targetChangeSetId)
          setNotice('批量审核决定已保存。');
      } catch (reason) {
        if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === targetChangeSetId)
          setError(`批量审核已提交成功，但详情刷新失败，请重新加载。 ${getApiErrorMessage(reason)}`);
      }
    } finally { decisionInFlight.current = false; setReviewBusy(false); }
  };
  const editChange = async (operationId: string, value: ChangeOperationEdit) => {
    if (!reviewActionReady(graphId, changeSet) || !graphId || !changeSet || decisionInFlight.current) return;
    const targetChangeSetId = changeSet.id;
    decisionInFlight.current = true;
    setReviewBusy(true); setError(null);
    try {
      await graphV1Api.editChange(graphId, targetChangeSetId, operationId, value);
      await refreshChangeSets(graphId, targetChangeSetId);
    }
    catch (reason) { setError(`候选修改失败：${getApiErrorMessage(reason)}`); }
    finally { decisionInFlight.current = false; setReviewBusy(false); }
  };
  const reviewSemantics = async () => {
    if (!reviewActionReady(graphId, changeSet) || !graphId || !changeSet || decisionInFlight.current) return;
    const targetChangeSetId = changeSet.id;
    decisionInFlight.current = true;
    setReviewBusy(true); setError(null);
    try {
      setReviewReport(await graphV1Api.reviewChangeSet(graphId, targetChangeSetId));
      await refreshChangeSets(graphId, targetChangeSetId);
    } catch (reason) { setError(`语义复核失败：${getApiErrorMessage(reason)}`); }
    finally { decisionInFlight.current = false; setReviewBusy(false); }
  };
  const applyChangeSet = async () => {
    if (!reviewActionReady(graphId, changeSet) || !graphId || !changeSet || reviewDetailLoading
      || reviewDetailError || reviewBusy || decisionInFlight.current) {
      setError('当前候选详情尚未完成核对，请重新加载后再应用。'); return;
    }
    if (edit.pending.length || edit.status !== 'saved' || dirtyProperties) {
      setError('存在未确认的本地编辑，不能基于过期服务端状态应用候选。'); return;
    }
    const token = reviewContext.current.requestId;
    const targetGraphId = graphId;
    const targetChangeSetId = changeSet.id;
    const operationIds = changeSet.operations.filter(operation => operation.status === 'APPROVED').map(operation => operation.id);
    if (!operationIds.length) return;
    const key = privateStorageKey(`v1-changeset-apply-${graphId}-${changeSet.id}`);
    let intent: { requestId: string; operationIds: string[] };
    try {
      const stored = sessionStorage.getItem(key);
      intent = stored ? JSON.parse(stored) as typeof intent : { requestId: crypto.randomUUID(), operationIds };
      sessionStorage.setItem(key, JSON.stringify(intent));
    } catch {
      setError('无法持久化应用请求身份；为避免重复写入，本次没有发送。'); return;
    }
    decisionInFlight.current = true;
    setReviewBusy(true); setError(null);
    try {
      const verified = await graphV1Api.loadChangeSet(targetGraphId, targetChangeSetId);
      if (!reviewActionReady(targetGraphId, changeSet, token)) return;
      const completed = intent.operationIds.every(id => verified.operations.some(operation => operation.id === id && operation.status === 'APPLIED'));
      if (!completed) await graphV1Api.applyChangeSet(targetGraphId, targetChangeSetId, intent.requestId, intent.operationIds);
      sessionStorage.removeItem(key);
      if (!reviewActionReady(targetGraphId, changeSet, token)) return;
      setApplyUnknown(false);
      await refreshChangeSets(targetGraphId, targetChangeSetId);
      setNotice(completed ? '已核对：上次请求已在服务端提交，正式图谱已刷新。' : '候选已原子应用，正式图谱已刷新。');
      setReloadKey(value => value + 1);
    } catch (reason) {
      if (graphIdRef.current === targetGraphId && reviewContext.current.changeSetId === targetChangeSetId) {
        setApplyUnknown(true);
        setError(`应用结果未确认；候选和幂等请求身份已保留，请核对后重试。 ${getApiErrorMessage(reason)}`);
      }
    } finally { decisionInFlight.current = false; setReviewBusy(false); }
  };

  const selectCandidateOperation = useCallback((operationId: string, locate = true) => {
    setSelectedOperationId(operationId);
    if (!locate) return;
    const targetId = displayedProjection?.operationTargetIds.get(operationId);
    const target = displayedProjection?.nodes.find(node => node.id === targetId);
    if (target) requestAnimationFrame(() => fitView({ nodes: [target], duration: 250, padding: .8 }));
  }, [displayedProjection, fitView]);
  const handleNodeDragStop = useCallback((_: unknown, node: Node) => {
    if (node.data?.candidateOperationId || historyMode || reviewMode || !edit.writer || !snapshot || !projection) return;
    const previous = snapshot.positions.find(item => item.conceptId === node.id) ?? {
      conceptId: node.id, ...(projection.nodes.find(item => item.id === node.id)?.position ?? { x: 0, y: 0 }),
      manuallyPositioned: true };
    if (Math.abs(previous.x - node.position.x) < .01 && Math.abs(previous.y - node.position.y) < .01) return;
    enqueueEdit({ kind: 'moveConcept', position: { conceptId: node.id,
      x: node.position.x, y: node.position.y, manuallyPositioned: true },
      previousPosition: previous });
  }, [enqueueEdit, edit.writer, historyMode, reviewMode, snapshot, projection]);
  const handleNodeClick = useCallback((_: unknown, node: Node) => {
    if (node.data?.studioCandidate) return;
    if (node.data?.candidateOperationId) { selectCandidateOperation(String(node.data.candidateOperationId), false); return; }
    if (reviewMode || historyMode) return;
    setSelectedConceptId(node.id); setSelectedRelationId(null);
  }, [reviewMode, historyMode, selectCandidateOperation]);
  const handleEdgeClick = useCallback((_: unknown, edge: Edge) => {
    if (edge.data?.studioCandidate) return;
    const operationId = edge.data?.candidateOperationId;
    if (operationId) selectCandidateOperation(String(operationId), false);
    else if (!reviewMode && !historyMode) { setSelectedRelationId(edge.id); setSelectedConceptId(null); }
  }, [reviewMode, historyMode, selectCandidateOperation]);
  const handlePaneClick = useCallback(() => {
    if (reviewMode || historyMode) return;
    setSelectedConceptId(null); setSelectedRelationId(null);
  }, [reviewMode, historyMode]);

  const rearrange = (scope: 'local' | 'whole') => {
    if (!snapshot || !projection || !edit.writer || edit.status !== 'saved' || historyMode || reviewMode) return;
    if (scope === 'local' && !selectedConceptId) { setNotice('请先选择一个概念，再执行邻域重排。'); return; }
    if (!window.confirm(scope === 'whole'
      ? '整体重排将替换当前人工坐标。原布局会保留在 View 历史中，可从历史检查点恢复。继续？'
      : '重排所选概念及其一跳邻居？已有人工坐标会保留。')) return;
    const full = leftToRightLayout(snapshot.concepts, snapshot.relations);
    const affected = new Set<string>();
    if (scope === 'whole') snapshot.concepts.forEach(item => affected.add(item.id));
    else {
      affected.add(selectedConceptId!);
      snapshot.relations.forEach(item => {
        if (item.sourceConceptId === selectedConceptId) affected.add(item.targetConceptId);
        if (item.targetConceptId === selectedConceptId) affected.add(item.sourceConceptId);
      });
    }
    let positions = full;
    if (scope === 'local') {
      const subset = snapshot.concepts.filter(item => affected.has(item.id));
      const local = leftToRightLayout(subset, snapshot.relations.filter(item => affected.has(item.sourceConceptId)
        && affected.has(item.targetConceptId)));
      const anchor = projection.nodes.find(item => item.id === selectedConceptId)?.position ?? { x: 0, y: 0 };
      const origin = local.get(selectedConceptId!) ?? { x: 0, y: 0 };
      positions = new Map([...local].map(([id, point]) => [id,
        { x: point.x + anchor.x - origin.x, y: point.y + anchor.y - origin.y }]));
    }
    const target = [...affected].filter(id => scope === 'whole' ||
      !snapshot.positions.some(position => position.conceptId === id && position.manuallyPositioned))
      .map(id => ({ conceptId: id, ...(positions.get(id) ?? { x: 0, y: 0 }), manuallyPositioned: false }));
    if (!target.length) { setNotice('邻域节点都有人工作标，未改变布局。'); return; }
    if (edit.enqueue({ kind: 'layoutPositions', positions: target, removeIds: [] }))
      setNotice(scope === 'whole' ? '整体布局已加入 View 同步队列；可撤销或从布局历史恢复。'
        : '邻域布局已加入 View 同步队列；其他节点坐标未改变。');
  };

  useEffect(() => {
    const shortcuts = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || historyMode || reviewMode) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest('dialog,input,textarea,[contenteditable="true"]')) return;
      if (event.key.toLowerCase() === 'z' && !event.shiftKey && canUndoEdit) {
        event.preventDefault(); undoEdit();
      } else if ((event.key.toLowerCase() === 'y' || (event.key.toLowerCase() === 'z' && event.shiftKey))
        && canRedoEdit) { event.preventDefault(); redoEdit(); }
    };
    window.addEventListener('keydown', shortcuts);
    return () => window.removeEventListener('keydown', shortcuts);
  }, [undoEdit, redoEdit, canUndoEdit, canRedoEdit, historyMode, reviewMode]);

  const canvasNodes = useMemo(() => (historicProjection?.nodes ?? displayedProjection?.nodes ?? []).map(node =>
    node.selected === (node.id === selectedConceptId && !historyMode) ? node
      : { ...node, selected: node.id === selectedConceptId && !historyMode }),
  [historicProjection, displayedProjection, selectedConceptId, historyMode]);
  const canvasEdges = useMemo(() => (historicProjection?.edges ?? displayedProjection?.edges ?? []).map(edge =>
    edge.selected === (edge.id === selectedRelationId && !historyMode) ? edge
      : { ...edge, selected: edge.id === selectedRelationId && !historyMode }),
  [historicProjection, displayedProjection, selectedRelationId, historyMode]);
  const previewOperations = useMemo(() => {
    if (historyMode || reviewMode) return null;
    const live = studioPreview?.graphId === graphId ? studioPreview?.operations : undefined;
    const ops = live ?? scene?.branches.flatMap(b => b.operations) ?? [];
    const combined = showHistory ? [...ops, ...historyEdges] : ops;
    return combined.length ? combined : null;
  }, [historyMode, reviewMode, studioPreview, graphId, scene, showHistory, historyEdges]);
  // Share one projection between the editable canvas and the read-only chat window.
  const { nodes: viewNodes, edges: viewEdges } = useMemo(() => {
    const reviewed = new Set(scene?.last?.operations.map(op => op.id));
    const baseEdges = canvasEdges.map(edge => reviewed.has(edge.id) ? {
      ...edge, type: 'default', style: {stroke:'#398b80'},
      markerEnd: {type: MarkerType.ArrowClosed, color:'#398b80'},
    } : edge);
    if (!previewOperations) return { nodes: canvasNodes, edges: baseEdges };
    const canvasNodeIds = new Set(canvasNodes.map(node => node.id));
    const canvasEdgeIds = new Set(canvasEdges.map(edge => edge.id));
    const previewOrigin = canvasNodes.reduce((max, node) =>
      Math.max(max, node.position.x + Math.min(204, Math.max(80, node.data.label.length * 14 + 36)) + 74), 0);
    // Share visual endpoints only. Review operations and their immutable IDs stay separate.
    const key = (label:string)=>label.normalize('NFKC').trim().replace(/\s+/g,' ').toLowerCase();
    const endpoints = new Map(canvasNodes.filter(n=>!n.data.assertion).map(n=>[key(n.data.label),n.id]));
    const aliases = new Map<string,string>();
    for (const op of previewOperations) {
      if(op.kind!=='CREATE_CONCEPT') continue;
      const existing=endpoints.get(key(op.label));
      if(existing && existing!==op.id) aliases.set(op.id,existing);
      else endpoints.set(key(op.label),op.id);
    }
    const candidates = previewOperations.filter(op => !aliases.has(op.id) &&
      !canvasNodeIds.has(op.id) && (op.kind === 'CREATE_CONCEPT' || op.kind.endsWith('_ASSERTION')
        || op.kind === 'RESTORE_CONCEPT' && !canvasNodeIds.has(op.entity_id ?? '')));
    const boundEntities = new Map(previewOperations.flatMap(op => op.kind.startsWith('BIND') && op.entity_id
      ? [[op.id, op.entity_id] as const] : []));
    for(const [id,target] of aliases) boundEntities.set(id,target);
    const visible = new Set([...canvasNodeIds,...candidates.map(o=>o.id)]);
    const drawn = new Set(canvasEdges.map(edge => JSON.stringify([edge.source,edge.target,edge.label])));
    const studioEdges: Edge[] = previewOperations.flatMap(op =>
      (op.kind === 'CREATE_RELATION' || op.kind === 'RESTORE_RELATION') && !canvasEdgeIds.has(op.id)
      && !canvasEdgeIds.has(op.entity_id ?? '') && op.source && op.target ? [{
        id: op.id, source: boundEntities.get(op.source) ?? op.source,
        target: boundEntities.get(op.target) ?? op.target,
        label: isCategoryCode(op.label) ? '关系待修正' : op.label, focusable: false,
        markerEnd: { type: MarkerType.ArrowClosed, color: '#398b80' },
        sourceHandle: 'right', targetHandle: 'left', data: { studioCandidate: true },
        style: { stroke: '#398b80', strokeDasharray: '5 4' },
      }] : []).filter(edge=>{
        const signature=JSON.stringify([edge.source,edge.target,edge.label]);
        if(!visible.has(edge.source)||!visible.has(edge.target)||edge.source===edge.target||drawn.has(signature)) return false;
        drawn.add(signature);
        return true;
      });
    for (const operation of previewOperations) {
      for (const participant of operation.participants ?? []) {
        const target = participant.concept_operation
          ? boundEntities.get(participant.concept_operation) ?? participant.concept_operation : participant.concept_id;
        if (!target) continue;
        studioEdges.push({ id: `assertion-participant:${operation.id}:${participant.id}`, source: operation.id,
          target,
          label: participant.role, focusable: false,
          sourceHandle: 'right', targetHandle: 'left', data: { studioCandidate: true }, style: { stroke: '#7545a1', strokeDasharray: '5 4' } });
      }
    }
    const removedEntities = new Set(previewOperations.flatMap(op =>
      op.kind.startsWith('DELETE') && op.entity_id ? [op.entity_id] : []));

    const positions = leftToRightLayout(candidates, studioEdges.map(edge => ({
      sourceConceptId: edge.source, targetConceptId: edge.target,
    })));
    const placed = placePreview(layoutMemory, canvasNodes, candidates, positions, previewOrigin);
    const studioNodes: Node[] = candidates.map(op => {
      const point = placed.get(op.id)!;
      return {
        id: op.id, type: 'custom', className: 'studio-candidate',
        position: point,
        data: { label: op.label, readOnly: true, hasChildren: false, studioCandidate: true,
          assertion: op.kind.endsWith('_ASSERTION') },
        draggable: false, connectable: false, selectable: false,
      };
    });
    const nodes = [...canvasNodes.map(node => removedEntities.has(node.id)
      ? { ...node, style: { ...node.style, outline: '2px dashed #a13d36', opacity: .65 } } : node),
      ...studioNodes];
    const ids = new Set(nodes.map(node => node.id));
    const edges = [...baseEdges.map(edge => removedEntities.has(edge.id)
      ? { ...edge, data: { ...edge.data, color: '#a13d36' }, style: { ...edge.style, stroke: '#a13d36', strokeDasharray: '5 4' } } : edge),
      ...studioEdges.filter(edge => ids.has(edge.source) && ids.has(edge.target))];
    return { nodes, edges };
  }, [canvasNodes, canvasEdges, previewOperations, layoutMemory, scene]);
  useEffect(() => {
    if (!graphId || snapshot?.graph.id !== graphId || !previewOperations) return;
    for (const node of viewNodes) layoutMemory.set(node.id, node.position);
    for (const [id,point] of layoutMemory) cachedLayout.set(id, point);
    storePreviewLayout(graphId, layoutMemory);
  }, [graphId, snapshot?.graph.id, previewOperations, viewNodes, layoutMemory, cachedLayout]);

  return <div className="v1-workspace" data-drawer={drawer} onKeyDown={event => {
    if (event.key === 'Escape') setDrawer(null);
  }}>
    {graphAction && <dialog ref={graphDialog} className="kn-graph-dialog" aria-labelledby="graph-action-title"
      onCancel={event => { event.preventDefault(); if (!submittingGraph.current) setGraphAction(null); }}
      onKeyDown={event => event.stopPropagation()}>
      <form onSubmit={event => { event.preventDefault(); void changeGraph(); }}>
        <h2 id="graph-action-title">{graphAction.recycle ? '删除图谱？' : '重命名图谱'}</h2>
        {graphAction.recycle ? <p>「<strong>{graphAction.graph.title}</strong>」将移入回收站。图谱和关联的 AI 会话将从工作台中移除。</p>
          : <label htmlFor="graph-new-title">图谱名称
              <input id="graph-new-title" ref={renameInput} maxLength={1000} value={graphTitle}
                disabled={changingGraph} onChange={e => { setGraphTitle(e.target.value); setActionError(''); }} />
            </label>}
        {(graphBlocked || actionError) && <p role="alert">{graphBlocked || actionError}</p>}
        <div>
          <button type="button" disabled={changingGraph} onClick={() => setGraphAction(null)}>取消</button>
          <button type="submit" className={graphAction.recycle ? 'kn-primary kn-delete-confirm' : 'kn-primary'}
            disabled={changingGraph || !!graphBlocked || (!graphAction.recycle && (!graphTitle.trim() || graphTitle.trim() === graphAction.graph.title))}>
            {changingGraph ? '正在处理…' : graphAction.recycle ? '确认删除' : '保存名称'}
          </button>
        </div>
      </form>
    </dialog>}
    <header className="kn-header">
      <button className="kn-mobile" aria-label="我的图谱" onClick={() => setDrawer('graphs')}><PanelLeft size={18}/></button>
      <strong className="v1-toolbar-title">{snapshot?.graph.title ?? '知识图谱工作台'}</strong>
      {snapshot && pythonGraphService && <button type="button" aria-label="修改当前图谱名称" title="重命名图谱"
        onClick={() => openGraphAction(snapshot.graph, false)}><Pencil size={15}/></button>}
      {snapshot && <>
      <span className="v1-version">知识 {edit.confirmed?.graph.knowledgeRevision ?? '—'} · 笔记 {edit.confirmed?.graph.annotationRevision ?? '—'} · 视图 {edit.confirmed?.graph.viewRevision ?? '—'}</span>
      <span className={`v1-save-status v1-save-status--${edit.status}`} role="status">
        {({ loading: '读取中', saved: '已保存', pending: '待保存', saving: '正在保存', failed: '保存失败', conflict: '版本冲突', readonly: '只读标签页' })[edit.status]}
      </span>
      <button type="button" className="kn-primary" onClick={createConcept} disabled={!snapshot || !edit.writer || historyMode || reviewMode}><Plus size={16}/>新增概念</button>
      <button type="button" onClick={edit.undo} disabled={!edit.canUndo} aria-label="撤销" title="撤销"><Undo2 size={17}/></button>
      <button type="button" onClick={edit.redo} disabled={!edit.canRedo} aria-label="重做" title="重做"><Redo2 size={17}/></button>
      <button type="button" onClick={() => { setDrawer('properties'); setHistoryMode(true); closeReviewMode(); setDocumentOpen(false); }}
        disabled={!snapshot || historyMode} aria-label="知识历史" title="知识历史"><History size={17}/><span>知识历史</span></button>
      <button type="button" onClick={() => fitView({ duration: 250, padding: .18 })} disabled={!snapshot} aria-label="适配画布" title="适配画布"><Maximize size={16}/></button>
      <button popoverTarget="graph-actions" aria-label="更多操作" title="更多操作"><Ellipsis size={19}/></button>
      <button className="kn-mobile" aria-label="筛选与属性" onClick={() => setDrawer('properties')}><SlidersHorizontal size={17}/></button>
      {!primaryStudio && <div className="kn-legacy">
      {!primaryStudio && <>
        <input className="v1-explore-input" aria-label="探索概念" value={exploreQuery}
          onChange={event => setExploreQuery(event.target.value)} placeholder="输入概念开始探索" maxLength={240}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); void startExploration(); } }} />
        <button type="button" onClick={() => void startExploration()} disabled={!snapshot || agentBusy || !exploreQuery.trim()}>
          探索
        </button>
        <button type="button" onClick={() => { setDocumentOpen(value => !value); closeReviewMode(); }} disabled={!snapshot}>
          导入文档{documentRun && activeDocumentStatus(documentRun.status) ? ` (${documentRun.completedChunks}/${documentRun.totalChunks})` : ''}
        </button>
        <button type="button" onClick={openReview} disabled={!snapshot || reviewBusy}>
          审查候选{changeSets.length ? ` (${changeSets.length})` : ''}
        </button>
      </>}
      </div>}
      <div popover="auto" id="graph-actions" onClick={event => {
        if ((event.target as Element).closest('button')) event.currentTarget.hidePopover();
      }}>
      <button type="button" onClick={() => { setFocusId(null); setCollapsedIds(new Set()); setSearch(''); setNotice(null); }}>重置视图</button>
      <button type="button" onClick={() => rearrange('local')}
        disabled={!snapshot || !selectedConceptId || !edit.writer || edit.status !== 'saved' || historyMode || reviewMode}>邻域重排</button>
      <button type="button" onClick={() => rearrange('whole')}
        disabled={!snapshot || !edit.writer || edit.status !== 'saved' || historyMode || reviewMode}>整体重排</button>
      <button type="button" onClick={() => {
        if (!dirtyProperties || window.confirm('属性编辑尚未保存。确定重新读取吗？'))
          setReloadKey(value => value + 1);
      }} disabled={!graphId}>重新读取</button>
      {pythonGraphService && <>
        <button type="button" onClick={() => snapshot && openGraphAction(snapshot.graph, false)}
          disabled={!snapshot || !edit.writer || edit.status !== 'saved' || dirtyProperties || changingGraph}>重命名图谱</button>
        <button type="button" className="kn-danger" onClick={() => snapshot && openGraphAction(snapshot.graph, true)}
          disabled={!snapshot || !edit.writer || edit.status !== 'saved' || dirtyProperties || changingGraph}>删除图谱</button>
      </>}
      </div>
      </>}
    </header>
    {drawer && <button className="kn-shade" aria-label="关闭侧栏" onClick={() => setDrawer(null)}/>}
    <aside className="v1-sidebar">
      <Brand />
      <form className="v1-create" onSubmit={event => { event.preventDefault(); void createGraph(); }}>
        <label htmlFor="v1-graph-title">新图谱名称</label>
        <input ref={graphName} id="v1-graph-title" value={creationIntent?.title ?? createTitle}
          onChange={event => setCreateTitle(event.target.value)} disabled={creating || !!creationIntent}
          placeholder="例如，机器学习笔记" />
        <button className="kn-primary" type="submit" disabled={creating || !(creationIntent?.title ?? createTitle.trim())}>
          <Plus size={16}/>{creating ? '创建中…' : creationIntent ? '重试创建' : '创建空图谱'}
        </button>
      </form>
      <div className="kn-list-title"><FolderOpen size={17}/>我的图谱 <small>{graphs.length}</small>
      <button type="button" title="刷新列表" aria-label="刷新列表" className="v1-refresh" onClick={() => refreshList().catch(reason => setError(getApiErrorMessage(reason)))}>
        <RefreshCw size={15}/>
      </button></div>
      {loadingList && <p>正在加载图谱…</p>}
      {!loadingList && graphs.length === 0 && <p>创建的图谱会显示在这里。</p>}
      <ul className="v1-graph-list">
        {graphs.map(graph => <li key={graph.id}>
          <button type="button" className={graph.id === graphId ? 'active' : ''}
            onClick={() => { navigateGraph(graph.id); setDrawer(null); }}>
            <Workflow size={16}/>
            <span title={graph.title}>{graph.title}</span>
          </button>
          {pythonGraphService && <>
            <button type="button" className="kn-graph-tool" title="重命名图谱" aria-label={`重命名图谱 ${graph.title}`}
              onClick={() => openGraphAction(graph, false)}><Pencil size={15}/></button>
            <button type="button" className="kn-graph-tool kn-graph-delete" title="删除图谱" aria-label={`删除图谱 ${graph.title}`}
              onClick={() => openGraphAction(graph, true)}><Trash2 size={15}/></button>
          </>}
        </li>)}
      </ul>
      {user && <footer><b>{user.slice(0,1).toUpperCase()}</b><span>{user}</span>
        <button onClick={onLogout} title="退出登录" aria-label="退出登录"><LogOut size={17}/></button>
      </footer>}
    </aside>

    <main className="v1-canvas">
      {(error || edit.error) && <div className="v1-alert" role="alert">{error || edit.error}
        {!!edit.pending.length && <button type="button" onClick={edit.retry}>核对服务端并重试</button>}
        {edit.brokenLink && edit.writer && <button type="button" onClick={() => void edit.discardConflict()}>放弃失效连线</button>}
        {edit.status === 'conflict' && <button type="button" onClick={() => void edit.discardConflict()}>
          放弃本地冲突操作并重新读取
        </button>}
      </div>}
      {notice && <div className="v1-notice" role="status">{notice}</div>}
      {documentOpen && <DocumentImportPanel run={documentRun} details={documentDetails} busy={documentBusy}
        connection={documentConnection} task={documentTask}
        onUpload={file => void uploadDocument(file)} onPaste={(title, format, content) => void pasteDocument(title, format, content)}
        onCancel={() => void cancelDocument()} onRetry={() => void retryDocument()}
        onOpenReview={openDocumentReview} onClose={() => setDocumentOpen(false)} />}
      {!!edit.pending.length && <div className="v1-pending">{edit.pending.length} 项待确认修改保存在本机；切换图谱后可返回处理。
        {edit.status === 'pending' && <button type="button" onClick={edit.retry}>核对并提交</button>}
      </div>}
      {agentRun && <ExplorationAgentPanel run={agentRun} observations={agentObservations} busy={agentBusy}
        connection={agentConnection} task={agentTask}
        reviewStatus={changeSets.find(item => item.id === agentRun.changeSetId)?.status ?? null}
        applyUnknown={applyUnknown && changeSet?.id === agentRun.changeSetId}
        onCancel={() => void cancelAgent()} onRetry={() => void retryAgent()}
        onClarify={(choice, freeText) => void clarifyAgent(choice, freeText)}
        onOpenReview={() => {
          if (!agentRun.changeSetId) return;
          openedAgentChangeSet.current = null;
          refreshChangeSets(graphId!, agentRun.changeSetId).then(selected => {
            if (!selected || selected.id !== agentRun.changeSetId || graphIdRef.current !== graphId) return;
            openReviewMode(); setSelectedOperationId(selected.operations[0]?.id ?? null);
          }).catch(reason => setError(getApiErrorMessage(reason)));
        }} onDismiss={() => setAgentRun(null)} />}
      {edit.status === 'loading' && !snapshot && <div className="v1-empty">正在读取完整图谱…</div>}
      {!loadingList && edit.status !== 'loading' && !snapshot && <div className="kn-welcome">
        <StudioArt/>
        <h1>{graphs.length ? '打开一张知识图谱' : '创建你的第一张知识图谱'}</h1>
        <p>{graphs.length ? '从列表中选择已有图谱，或创建一张新图谱。' : '添加概念、连接关系，或与 AI 一起梳理想法。'}</p>
        <button className="kn-primary" onClick={focusCreation}><Plus size={17}/>新建图谱</button>
      </div>}
      {snapshot && projection && displayedProjection && <>
        <div className="v1-canvas-summary">{historyMode && historySnapshot ? `历史只读 V${historyRevision} · ` : ''}完整知识：{historicProjection?.totalConcepts ?? projection.totalConcepts} 个概念、{historicProjection?.totalRelations ?? projection.totalRelations} 条关系 · 当前可见：{historicProjection?.nodes.length ?? projection.nodes.length} 个概念、{historicProjection?.edges.length ?? projection.edges.length} 条关系
          {!historyMode && !reviewMode && historyEdges.length > 0 && <button className="review-overlay" onClick={toggleHistory}>{showHistory ? "隐藏" : "显示"}上次未应用的 {historyEdges.length} 条关系</button>}
          {reviewMode && changeSet && ` · 候选预览：${displayedProjection.candidateNodeIds.size} 节点、${displayedProjection.candidateEdgeIds.size} 关系`}</div>
        <ReactFlow key={snapshot.graph.id}
          nodes={viewNodes} edges={viewEdges}
          nodeTypes={nodeTypes} edgeTypes={edgeTypes} fitView
          nodesDraggable={edit.writer && !historyMode && !reviewMode}
          nodesConnectable={edit.writer && !historyMode && !reviewMode}
          edgesUpdatable={false} onConnect={connect}
          deleteKeyCode={null}
          onNodeDragStop={handleNodeDragStop} onNodeClick={handleNodeClick}
          onEdgeClick={handleEdgeClick} onPaneClick={handlePaneClick}>
          <Background color="#c7dbd6" gap={22} /><Controls showInteractive={false} />
        </ReactFlow>
        {!snapshot.concepts.length && !previewOperations && !historyMode && !reviewMode &&
          <div className="kn-welcome kn-start">
            <StudioArt/><h2>从一个概念开始</h2>
            <p>添加第一个节点，或打开「AI 聊天」探索主题。</p>
            <button className="kn-primary" disabled={!edit.writer} onClick={createConcept}><Plus size={16}/>添加第一个概念</button>
          </div>}
      </>}
      {import.meta.env.VITE_STUDIO_PYTHON === '1' && graphId
        && <StudioChat sceneReady={!!scene} reviewed={!!scene?.last} historyControl={historyEdges.length > 0 && <button className="review-overlay" onClick={toggleHistory}>{showHistory ? "隐藏" : "显示"}上次未应用的 {historyEdges.length} 条关系</button>} formal={snapshot?.concepts ?? []} key={`${graphId}:${historyTarget?.task_id ?? ''}`} graphId={graphId} initialTarget={historyTarget}
          knowledgeRevision={edit.status !== 'loading' && edit.confirmed?.graph.id === graphId ? edit.confirmed.graph.knowledgeRevision : undefined}
          applyBlock={edit.status === 'failed' || edit.status === 'conflict' ? <div role="alert">
            <p>{edit.brokenLink ? '有一条本地连线未保存，端点概念不存在。' : edit.error || '请返回图谱处理未保存的修改。'}</p>
            {edit.writer && !!edit.pending.length && <button onClick={edit.retry}>重试保存</button>}
            {edit.writer && edit.brokenLink && <button onClick={() => void edit.discardConflict()}>放弃失效连线</button>}
          </div> : snapshot?.graph.id !== graphId || edit.status === 'loading' ? <p>正在读取图谱…</p>
            : !edit.writer ? <p>{edit.error || '当前图谱只读，请在可编辑的标签页审核。'}</p>
            : edit.pending.length || edit.status !== 'saved' ? <p>正在保存图谱修改，保存后即可应用。</p>
            : dirtyProperties ? <p>请返回图谱保存正在编辑的属性。</p>
            : historyMode || reviewMode ? <p>请先返回图谱退出历史或候选预览。</p> : null}
          onPreview={previewStudio} onApplied={appliedStudio} nodes={viewNodes} edges={viewEdges} />}
    </main>

    {snapshot && historyMode && graphId ? <HistoryPanel graphId={graphId} current={snapshot}
      canRestore={edit.writer && edit.status === 'saved' && !edit.pending.length && !dirtyProperties}
      onPreview={previewHistory} onCandidate={candidate => {
        setHistoryMode(false); previewHistory(null, null);
        if ('chat_id' in candidate) {
          setStudioHistory({ graphId, target: candidate });
          return;
        }
        void refreshChangeSets(graphId, candidate.id).then(selected => {
          if (!selected || selected.id !== candidate.id || graphIdRef.current !== graphId) return;
          openReviewMode(); setSelectedOperationId(selected.operations[0]?.id ?? null);
        }).catch(reason => setError(getApiErrorMessage(reason)));
      }} onRestored={() => { setHistoryMode(false); previewHistory(null, null); setReloadKey(value => value + 1); }}
      onClose={() => { setHistoryMode(false); previewHistory(null, null); }} />
      : snapshot && reviewMode ? <ChangeSetReviewPanel snapshot={snapshot} changeSets={changeSets}
      changeSet={changeSet} selectedChangeSetId={reviewContext.current.changeSetId} detailLoading={reviewDetailLoading}
      detailError={reviewDetailError} selectedOperationId={selectedOperationId} report={reviewReport}
      busy={reviewBusy} targetReady={reviewActionReady(graphId, changeSet)} applyUnknown={applyUnknown}
      manualEditsPending={!!edit.pending.length || edit.status !== 'saved' || dirtyProperties}
      onSelectChangeSet={selectChangeSet} onSelectOperation={selectCandidateOperation}
      onDecision={decideChange} onDecideAll={decideAllChanges} onEdit={editChange}
      onReview={reviewSemantics} onApply={applyChangeSet}
      onReload={() => graphId && refreshChangeSets(graphId, reviewContext.current.changeSetId).catch(reason => setError(getApiErrorMessage(reason)))}
      onExit={closeReviewMode} /> : snapshot && <aside className="v1-inspector">
      <h2>图谱属性</h2>
      <label htmlFor="v1-search">筛选概念</label>
      <input id="v1-search" value={search} onChange={event => setSearch(event.target.value)}
        placeholder="按名称或定义搜索" />
      {search.trim() && <div className="v1-search-results" aria-label="快速定位结果">
        {snapshot.concepts.filter(item => filterConceptIds?.has(item.id)).slice(0, 20).map(item =>
          <button type="button" key={item.id} onClick={() => {
            setSelectedConceptId(item.id); setSelectedRelationId(null);
            const node = projection?.nodes.find(node => node.id === item.id);
            if (node) fitView({ nodes: [node], duration: 250, padding: .8 });
          }}>{item.label}</button>)}
        {(filterConceptIds?.size ?? 0) > 20 && <small>仅显示前 20 项，可继续输入缩小范围。</small>}
      </div>}
      {focusId && <button type="button" onClick={() => setFocusId(null)}>退出聚焦</button>}
      {selectedConcept ? <>
        <h2>概念</h2>
        <label htmlFor="v1-concept-label">名称</label>
        <input id="v1-concept-label" value={conceptLabel} onChange={event => setConceptLabel(event.target.value)} />
        <label htmlFor="v1-concept-definition">定义</label>
        <textarea id="v1-concept-definition" value={conceptDefinition} onChange={event => setConceptDefinition(event.target.value)} />
        <label htmlFor="v1-concept-disambiguation">消歧说明</label>
        <input id="v1-concept-disambiguation" value={conceptDisambiguation} onChange={event => setConceptDisambiguation(event.target.value)} />
        <button type="button" onClick={saveConcept} disabled={!edit.writer || !conceptLabel.trim()}>保存概念</button>
        <button type="button" onClick={() => setFocusId(selectedConcept.id)}>聚焦此概念</button>
        {!primaryStudio && <button type="button" onClick={() => void startExploration(selectedConcept)} disabled={agentBusy}>
          继续探索
        </button>}
        <button type="button" onClick={() => { edit.enqueue({ kind: 'deleteConcept', id: selectedConcept.id }); setSelectedConceptId(null); }} disabled={!edit.writer}>删除概念</button>
        <h3>笔记</h3>
        {noteLoaded ? <>
          <RichTextEditor key={`${graphId}-${selectedConcept.id}`} content={note} onChange={value => {
            setNote(value);
            try {
              if (graphId) localStorage.setItem(privateStorageKey(`v1-note-draft-${graphId}-${selectedConcept.id}`), value);
            } catch { setError('本地笔记草稿写入失败；刷新页面前请重试保存。'); }
          }} />
          <button type="button" onClick={saveNote} disabled={!edit.writer}>保存笔记</button>
          <button type="button" onClick={() => {
            setNote('');
            try {
              if (graphId) localStorage.setItem(privateStorageKey(`v1-note-draft-${graphId}-${selectedConcept.id}`), '');
            } catch { setError('本地笔记草稿写入失败；刷新页面前请重试保存。'); return; }
            if (graphId && edit.enqueue({ kind: 'updateAnnotation', conceptId: selectedConcept.id, content: '' }))
              setSubmittedNote({ graphId, conceptId: selectedConcept.id, content: '' });
          }} disabled={!edit.writer}>清空笔记</button>
        </> : <p>正在读取笔记…</p>}
      </> : selectedRelation ? <>
        <h2>关系</h2>
        <label htmlFor="v1-relation-label">自由标签</label>
        <input id="v1-relation-label" value={relationLabel} onChange={event => setRelationLabel(event.target.value)} />
        <label htmlFor="v1-relation-category">类别</label>
        <select id="v1-relation-category" value={relationCategory} onChange={event => setRelationCategory(event.target.value)}>
          {Object.entries(relationTypes).map(([category, text]) =>
            <option key={category} value={category}>{text}</option>)}</select>
        <label htmlFor="v1-relation-source">起点</label>
        <select id="v1-relation-source" value={relationSource} onChange={event => setRelationSource(event.target.value)}>
          {snapshot.concepts.map(concept => <option key={concept.id} value={concept.id}>{concept.label} · {concept.id.slice(0, 8)}</option>)}
        </select>
        <label htmlFor="v1-relation-target">终点</label>
        <select id="v1-relation-target" value={relationTarget} onChange={event => setRelationTarget(event.target.value)}>
          {snapshot.concepts.map(concept => <option key={concept.id} value={concept.id}>{concept.label} · {concept.id.slice(0, 8)}</option>)}
        </select>
        <button type="button" onClick={saveRelation} disabled={!edit.writer}>保存关系</button>
        <button type="button" onClick={() => { edit.enqueue({ kind: 'deleteRelation', id: selectedRelation.id }); setSelectedRelationId(null); }} disabled={!edit.writer}>删除关系</button>
      </> : <div className="kn-help"><MousePointer2 size={21}/><h3>选择节点或连线</h3>
        <p>选中后可在这里编辑属性。拖动节点调整位置，从连接点拖向另一个节点即可建立关系。</p></div>}
    </aside>}
  </div>;
}
