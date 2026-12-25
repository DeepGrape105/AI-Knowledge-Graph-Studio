import axios, { type AxiosError } from 'axios';
import type { NodeDetailData } from '../types';
import type { Concept, DomainGraph, GraphSnapshot, Relation } from '../v1/types';
import type { BulkDecisionRequest, ChangeOperationEdit, ChangeSetApplyResult, ChangeSetDetail,
  GraphChangeSet, SingleDecisionRequest,
  SemanticReviewReport } from '../v1/changeSetTypes';
import type { AgentEntryPoint, AgentRun, AgentToolObservation } from '../v1/agentTypes';
import type { DocumentDetails, DocumentFormat, DocumentRun } from '../v1/documentTypes';
import type { TaskSnapshot } from '../v1/taskEvents';
import type { AnnotationCheckpoint, HistoryDomain, HistoryItem, HistoryPreview,
  KnowledgeDiff, RestoreObject, StudioRestoreTarget, ViewCheckpoint } from '../v1/historyTypes';
import { setupAuthInterceptor, getAuthToken, clearAuthToken } from '../auth';
import { isRecoveryMode } from '../recoveryMode';

const API_URL = import.meta.env.VITE_API_URL ?? '/api/graph';
export const pythonGraphService = import.meta.env.VITE_STUDIO_PYTHON === '1' &&
  import.meta.env.VITE_STUDIO_GRAPH_PYTHON !== '0';

const client = axios.create({
  baseURL: API_URL,
  timeout: 120_000,
});
const editHeaders = (operationId?: string) => operationId ? { headers: { 'X-Operation-Id': operationId } } : {};

/** V1 graph identity and read path; deliberately separate from Legacy box JSON APIs. */
export const graphV1Api = {
  list: async (): Promise<DomainGraph[]> => (await client.get<DomainGraph[]>('/v1')).data,
  load: async (graphId: string, signal?: AbortSignal): Promise<GraphSnapshot> =>
    (await client.get<GraphSnapshot>(`/v1/${encodeURIComponent(graphId)}`, { signal })).data,
  create: async (title: string, clientRequestId: string): Promise<GraphSnapshot> =>
    (await client.post<GraphSnapshot>('/v1', { title, clientRequestId })).data,
  rename: async (graphId: string, title: string, expectedTitle: string, operationId: string): Promise<DomainGraph> =>
    (await client.patch<DomainGraph>(`/v1/${graphId}`, { title, expectedTitle }, editHeaders(operationId))).data,
  recycle: async (graphId: string, operationId: string) =>
    client.delete(`/v1/${graphId}`, editHeaders(operationId)),
  createConcept: async (graphId: string, concept: Pick<Concept, 'id' | 'label' | 'definition' | 'disambiguation'>, expectedKnowledgeRevision: number, operationId?: string) =>
    (await client.post<{ id: string }>(`/v1/${graphId}/concepts`, { ...concept, expectedKnowledgeRevision }, editHeaders(operationId))).data,
  updateConcept: async (graphId: string, concept: Concept, expectedKnowledgeRevision: number, operationId?: string) =>
    client.put(`/v1/${graphId}/concepts/${concept.id}`, { ...concept, expectedKnowledgeRevision }, editHeaders(operationId)),
  deleteConcept: async (graphId: string, id: string, expectedKnowledgeRevision: number, operationId?: string) =>
    client.delete(`/v1/${graphId}/concepts/${id}`, { data: { expectedKnowledgeRevision }, ...editHeaders(operationId) }),
  restoreConcept: async (graphId: string, id: string, expectedKnowledgeRevision: number, operationId?: string) =>
    client.post(`/v1/${graphId}/concepts/${id}/restore`, { expectedKnowledgeRevision }, editHeaders(operationId)),
  createRelation: async (graphId: string, relation: Pick<Relation, 'id' | 'sourceConceptId' | 'targetConceptId' | 'label' | 'category'>, expectedKnowledgeRevision: number, operationId?: string) =>
    (await client.post<{ id: string }>(`/v1/${graphId}/relations`, { ...relation, expectedKnowledgeRevision }, editHeaders(operationId))).data,
  updateRelation: async (graphId: string, relation: Relation, expectedKnowledgeRevision: number, operationId?: string) =>
    client.put(`/v1/${graphId}/relations/${relation.id}`, { ...relation, expectedKnowledgeRevision }, editHeaders(operationId)),
  deleteRelation: async (graphId: string, id: string, expectedKnowledgeRevision: number, operationId?: string) =>
    client.delete(`/v1/${graphId}/relations/${id}`, { data: { expectedKnowledgeRevision }, ...editHeaders(operationId) }),
  restoreRelation: async (graphId: string, id: string, expectedKnowledgeRevision: number, operationId?: string) =>
    client.post(`/v1/${graphId}/relations/${id}/restore`, { expectedKnowledgeRevision }, editHeaders(operationId)),
  savePosition: async (graphId: string, conceptId: string, x: number, y: number, expectedViewRevision: number, operationId?: string) =>
    client.put(`/v1/${graphId}/positions/${conceptId}`, { x, y, expectedViewRevision }, editHeaders(operationId)),
  saveLayout: async (graphId: string, positions: { conceptId: string; x: number; y: number;
    manuallyPositioned: boolean }[], removeIds: string[], expectedViewRevision: number, operationId?: string) =>
    client.put(`/v1/${graphId}/positions/layout`, { positions, removeIds, expectedViewRevision },
      editHeaders(operationId)),
  getAnnotation: async (graphId: string, conceptId: string): Promise<string> =>
    (await client.get<{ content: string }>(`/v1/${graphId}/annotations/${conceptId}`)).data?.content ?? '',
  saveAnnotation: async (graphId: string, conceptId: string, content: string, expectedAnnotationRevision: number, operationId?: string) =>
    client.put(`/v1/${graphId}/annotations/${conceptId}`, { content, expectedAnnotationRevision }, editHeaders(operationId)),
  editReceipt: async (graphId: string, operationId: string): Promise<{ operationId: string;
    domain: 'KNOWLEDGE' | 'ANNOTATION' | 'VIEW'; resultRevision: number } | null> =>
    (await client.get(`/v1/${graphId}/operations/${operationId}`)).data ?? null,
  historyList: async (graphId: string, domain: HistoryDomain, before?: number): Promise<HistoryItem[]> =>
    (await client.get<HistoryItem[]>(`/v1/${graphId}/history/${domain.toLowerCase()}`,
      { params: before === undefined ? undefined : { before } })).data,
  historyPreview: async (graphId: string, revision: number): Promise<HistoryPreview> =>
    (await client.get<HistoryPreview>(`/v1/${graphId}/history/knowledge/${revision}/preview`)).data,
  historyDiff: async (graphId: string, revision: number): Promise<KnowledgeDiff> =>
    (await client.get<KnowledgeDiff>(`/v1/${graphId}/history/knowledge/${revision}/diff`)).data,
  annotationCheckpoint: async (graphId: string, revision: number): Promise<AnnotationCheckpoint> =>
    (await client.get<AnnotationCheckpoint>(`/v1/${graphId}/history/annotation/${revision}`)).data,
  viewCheckpoint: async (graphId: string, revision: number): Promise<ViewCheckpoint> =>
    (await client.get<ViewCheckpoint>(`/v1/${graphId}/history/view/${revision}`)).data,
  restoreCandidate: async (graphId: string, revision: number, entityKind: 'CONCEPT' | 'RELATION',
    entityId: string, expectedKnowledgeRevision: number, clientRequestId: string): Promise<GraphChangeSet> =>
    (await client.post<GraphChangeSet>(`/v1/${graphId}/history/knowledge/${revision}/restore-candidate`,
      { entityKind, entityId, expectedKnowledgeRevision, clientRequestId })).data,
  restoreObjects: async (graphId: string, revision: number, objects: RestoreObject[],
    expectedKnowledgeRevision: number, clientRequestId: string): Promise<StudioRestoreTarget> =>
    (await client.post<StudioRestoreTarget>(`/v1/${graphId}/history/knowledge/${revision}/restore-candidate`,
      { objects, expectedKnowledgeRevision, clientRequestId })).data,
  restoreAnnotation: async (graphId: string, revision: number, conceptId: string,
    expectedRevision: number, clientRequestId: string): Promise<{ annotationRevision: number }> =>
    (await client.post<{ annotationRevision: number }>(`/v1/${graphId}/history/annotation/${revision}/restore/${conceptId}`,
      { expectedRevision, clientRequestId })).data,
  restoreView: async (graphId: string, revision: number, expectedRevision: number,
    clientRequestId: string): Promise<{ viewRevision: number }> =>
    (await client.post<{ viewRevision: number }>(`/v1/${graphId}/history/view/${revision}/restore`,
      { expectedRevision, clientRequestId })).data,
  listChangeSets: async (graphId: string): Promise<GraphChangeSet[]> =>
    (await client.get<GraphChangeSet[]>(`/v1/${graphId}/changesets`)).data,
  loadChangeSet: async (graphId: string, changeSetId: string): Promise<ChangeSetDetail> =>
    (await client.get<ChangeSetDetail>(`/v1/${graphId}/changesets/${changeSetId}`)).data,
  decideChange: async (graphId: string, changeSetId: string, operationId: string,
    request: SingleDecisionRequest): Promise<GraphChangeSet> =>
    (await client.put<GraphChangeSet>(`/v1/${graphId}/changesets/${changeSetId}/operations/${operationId}/decision`,
      request)).data,
  decideAllChanges: async (graphId: string, changeSetId: string,
    request: BulkDecisionRequest): Promise<GraphChangeSet> =>
    (await client.put<GraphChangeSet>(`/v1/${graphId}/changesets/${changeSetId}/decision`, request)).data,
  editChange: async (graphId: string, changeSetId: string, operationId: string,
    edit: ChangeOperationEdit): Promise<GraphChangeSet> =>
    (await client.put<GraphChangeSet>(`/v1/${graphId}/changesets/${changeSetId}/operations/${operationId}`, edit)).data,
  reviewChangeSet: async (graphId: string, changeSetId: string): Promise<SemanticReviewReport> =>
    (await client.post<SemanticReviewReport>(`/v1/${graphId}/changesets/${changeSetId}/semantic-review`)).data,
  applyChangeSet: async (graphId: string, changeSetId: string, requestId: string,
    operationIds: string[]): Promise<ChangeSetApplyResult> =>
    (await client.post<ChangeSetApplyResult>(`/v1/${graphId}/changesets/${changeSetId}/apply`,
      { requestId, operationIds })).data,
  startExploration: async (graphId: string, request: { clientRequestId: string; entryPoint: AgentEntryPoint;
    query: string; conceptId?: string | null }): Promise<AgentRun> =>
    (await client.post<AgentRun>(`/v1/${graphId}/agent-runs`, request)).data,
  listExplorations: async (graphId: string): Promise<AgentRun[]> =>
    (await client.get<AgentRun[]>(`/v1/${graphId}/agent-runs`, { params: { limit: 10 } })).data,
  loadExploration: async (graphId: string, runId: string): Promise<AgentRun> =>
    (await client.get<AgentRun>(`/v1/${graphId}/agent-runs/${runId}`)).data,
  explorationObservations: async (graphId: string, runId: string): Promise<AgentToolObservation[]> =>
    (await client.get<AgentToolObservation[]>(`/v1/${graphId}/agent-runs/${runId}/observations`)).data,
  cancelExploration: async (graphId: string, runId: string): Promise<AgentRun> =>
    (await client.post<AgentRun>(`/v1/${graphId}/agent-runs/${runId}/cancel`)).data,
  retryExploration: async (graphId: string, runId: string): Promise<AgentRun> =>
    (await client.post<AgentRun>(`/v1/${graphId}/agent-runs/${runId}/retry`)).data,
  clarifyExploration: async (graphId: string, runId: string, choice: string, freeText = ''): Promise<AgentRun> =>
    (await client.post<AgentRun>(`/v1/${graphId}/agent-runs/${runId}/clarification`,
      { choice, freeText })).data,
  uploadDocument: async (graphId: string, clientRequestId: string, file: File): Promise<DocumentRun> => {
    const body = new FormData(); body.append('file', file);
    return (await client.post<DocumentRun>(`/v1/${graphId}/documents/upload`, body,
      { params: { clientRequestId } })).data;
  },
  importDocumentText: async (graphId: string, request: { clientRequestId: string; title: string;
    format: Exclude<DocumentFormat, 'PDF'>; content: string }): Promise<DocumentRun> =>
    (await client.post<DocumentRun>(`/v1/${graphId}/documents/text`, request)).data,
  listDocuments: async (graphId: string): Promise<DocumentRun[]> =>
    (await client.get<DocumentRun[]>(`/v1/${graphId}/documents`, { params: { limit: 10 } })).data,
  loadDocument: async (graphId: string, documentId: string): Promise<DocumentDetails> =>
    (await client.get<DocumentDetails>(`/v1/${graphId}/documents/${documentId}`)).data,
  cancelDocument: async (graphId: string, documentId: string): Promise<DocumentRun> =>
    (await client.post<DocumentRun>(`/v1/${graphId}/documents/${documentId}/cancel`)).data,
  retryDocument: async (graphId: string, documentId: string): Promise<DocumentRun> =>
    (await client.post<DocumentRun>(`/v1/${graphId}/documents/${documentId}/retry`)).data,
  taskSnapshot: async (graphId: string, runId: string): Promise<TaskSnapshot> =>
    (await client.get<TaskSnapshot>(`/v1/${graphId}/tasks/${runId}`)).data,
};

export function expireRecoverySessionIfCurrent(rejectedToken: string | undefined): void {
  if (isRecoveryMode && rejectedToken === `Bearer ${getAuthToken()}`) {
    clearAuthToken();
    window.dispatchEvent(new Event('knote:auth-expired'));
  }
}

setupAuthInterceptor(client, () => {
  const portalBaseUrl = import.meta.env.VITE_MODULE2_HOME_URL || '/';
  const currentUrl = encodeURIComponent(window.location.href);
  window.location.href = `${portalBaseUrl}/login?redirect=${currentUrl}`;
});

client.interceptors.response.use(
  response => response,
  error => {
    if (error.response?.status === 401) {
      if (isRecoveryMode) {
        // A late response from the previous account must not log out a new one.
        const rejectedToken = error.config?.headers?.get?.('Authorization');
        expireRecoverySessionIfCurrent(rejectedToken);
      } else {
        const portalBaseUrl = import.meta.env.VITE_MODULE2_HOME_URL || '/';
        const currentUrl = encodeURIComponent(window.location.href);
        window.location.href = `${portalBaseUrl}/login?redirect=${currentUrl}`;
      }
    }
    return Promise.reject(error);
  }
);

export function getApiErrorMessage(err: unknown): string {
  if (axios.isAxiosError(err)) {
    const ax = err as AxiosError;
    if (ax.code === 'ECONNABORTED') return '请求超时，请稍后重试';
    if (!ax.response) {
      return '无法连接模块二后端，请先启动后端（端口 8001）或执行 npm run dev:module2:stack';
    }
    const data = ax.response.data;
    if (typeof data === 'string') return data;
    if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') return data.detail;
    if (data && typeof data === 'object' && 'message' in data) {
      return String((data as { message: unknown }).message);
    }
    return `请求失败 (${ax.response.status})`;
  }
  if (err instanceof Error) return err.message;
  return '未知错误';
}

export function isApiConflict(err: unknown): boolean {
  return axios.isAxiosError(err) && err.response?.status === 409;
}

export function isApiResultUnknown(err: unknown): boolean {
  return axios.isAxiosError(err) && !err.response;
}

async function safeRequest<T>(fn: () => Promise<T>, fallback: T): Promise<T> {
  try {
    return await fn();
  } catch (err) {
    console.warn('[module2-api]', getApiErrorMessage(err));
    return fallback;
  }
}

export const api = {
  saveGraph: async (title: string, nodes: unknown[], edges: unknown[], boxType: string, clientRequestId?: string) => {
    const res = await client.post('/save', { title, nodes, edges, boxType, clientRequestId });
    return res.data;
  },

  loadGraph: async (id: string, boxType: string) => {
    const res = await client.get(`/load/${id}`, { params: { boxType } });
    return res.data;
  },

  listGraphs: async (boxType: string) => {
    return safeRequest(async () => {
      const res = await client.get('/list', { params: { boxType } });
      return res.data;
    }, []);
  },

  moveToRecycle: async (id: string, title: string, boxType: string) => {
    await client.post('/moveToRecycle', { id, boxType, title });
  },

  restoreFromRecycle: async (id: string) => {
    await client.post('/restoreFromRecycle', { id });
  },

  permanentDelete: async (id: string) => {
    await client.delete(`/permanentDelete/${id}`);
  },

  brainstormGenerate: async (topic: string, parentContext?: string) => {
    const params: Record<string, string> = { topic };
    if (parentContext) params.parentContext = parentContext;
    const res = await client.get('/generate', { params });
    return res.data;
  },

  analyzeText: async (text: string) => {
    const res = await client.post('/analyze', { text });
    return res.data;
  },

  updateGraph: async (
    id: string,
    title: string,
    nodes: unknown[],
    edges: unknown[],
    boxType: string,
  ) => {
    const res = await client.put(`/update/${id}`, { title, nodes, edges, boxType });
    return res.data;
  },

  healthCheck: async (): Promise<boolean> => {
    try {
      await client.get('/list', { params: { boxType: 'brainstorm' }, timeout: 5000 });
      return true;
    } catch {
      return false;
    }
  },

  /** 获取节点详情（AI摘要 + 笔记） */
  getNodeDetail: async (nodeId: string, nodeName: string, path?: string, signal?: AbortSignal): Promise<NodeDetailData> => {
    const params: Record<string, string> = { nodeName };
    if (path) params.path = path;
    const res = await client.get(`/node/${nodeId}/detail`, { params, signal });
    return res.data;
  },

  /** 保存节点笔记 */
  saveNote: async (nodeId: string, note: string): Promise<void> => {
    await client.post(`/node/${nodeId}/note`, { note });
  },

  /** 刷新 AI 摘要（重新生成） */
  refreshSummaries: async (nodeId: string, nodeName: string): Promise<NodeDetailData> => {
    const res = await client.get(`/node/${nodeId}/refresh`, { params: { nodeName } });
    return res.data;
  },

  /** 搜索相关摘要 */
  searchSummaries: async (nodeId: string, nodeName: string, keyword: string): Promise<NodeDetailData> => {
    const res = await client.get(`/node/${nodeId}/search`, { params: { nodeName, keyword } });
    return res.data;
  },

  /** 批量获取图谱的所有节点笔记 */
  getNodeNotes: async (graphId: string): Promise<Record<string, string>> => {
    const res = await client.get(`/notes/${graphId}`);
    return res.data || {};
  },

  /** 批量保存节点笔记 */
  saveNodeNotes: async (graphId: string, notes: Record<string, string>): Promise<void> => {
    await client.post(`/notes/${graphId}`, notes);
  },

  /** 删除节点笔记 */
  deleteNodeNote: async (graphId: string, nodeId: string): Promise<void> => {
    await client.delete(`/notes/${graphId}`, { params: { nodeId } });
  },
};
