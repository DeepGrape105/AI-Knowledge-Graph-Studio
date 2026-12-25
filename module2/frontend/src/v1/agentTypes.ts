export type AgentEntryPoint = 'NEW_CONCEPT' | 'EXPAND_CONCEPT';
export type AgentRunStatus =
  | 'CREATED' | 'EXPLORING' | 'TOOL_RUNNING' | 'VALIDATING' | 'WAITING_CLARIFICATION'
  | 'CANDIDATES_READY' | 'FAILED' | 'CANCELLED' | 'TIMED_OUT';

export type AgentRunStep =
  | 'RESOLVE_INTENT' | 'BUILD_GRAPH_CONTEXT' | 'PLAN_EXPLORATION' | 'SELECT_AND_EXECUTE_TOOLS'
  | 'EVALUATE_OBSERVATIONS' | 'BUILD_CANDIDATE_GRAPH' | 'RESOLVE_CANDIDATE_IDENTITY'
  | 'VALIDATE_KNOWLEDGE' | 'PERSIST_GRAPH_CHANGE_SET' | 'AWAIT_HUMAN_REVIEW';

export interface AgentUsage {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  estimatedCostUsd: number | null;
}

export interface AgentRun {
  id: string;
  graphId: string;
  ownerUserId: string;
  clientRequestId: string;
  entryPoint: AgentEntryPoint;
  sourceConceptId: string | null;
  query: string;
  status: AgentRunStatus;
  step: AgentRunStep;
  provider: string;
  model: string;
  baseKnowledgeRevision: number;
  changeSetId: string | null;
  clarification: { question?: string; options?: string[] };
  clarificationAnswer: string | null;
  errorCode: string | null;
  errorSummary: string | null;
  cancelRequested: boolean;
  attempt: number;
  roundsUsed: number;
  toolCallsUsed: number;
  usage: AgentUsage;
  startedAt: string | null;
  completedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface AgentToolObservation {
  id: string;
  runId: string;
  sequence: number;
  toolCallId: string;
  toolName: string;
  status: 'SUCCEEDED' | 'EMPTY' | 'FAILED' | 'TIMED_OUT';
  observation: Record<string, unknown>;
  sources: Array<{
    sourceId: string;
    title: string;
    url: string;
    excerpt: string;
    verificationStatus: 'VERIFIED' | 'UNVERIFIED' | 'CONFLICTED';
  }>;
  durationMs: number;
  createdAt: string;
}

export const activeAgentStatus = (status: AgentRunStatus) =>
  status === 'CREATED' || status === 'EXPLORING' || status === 'TOOL_RUNNING' || status === 'VALIDATING';
