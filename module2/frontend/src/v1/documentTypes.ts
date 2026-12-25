export type DocumentFormat = 'TXT' | 'MARKDOWN' | 'PDF';
export type DocumentStatus =
  | 'RECEIVED' | 'PARSING' | 'CHUNKING' | 'EXTRACTING' | 'NORMALIZING' | 'VALIDATING_EVIDENCE'
  | 'CANDIDATES_READY' | 'FAILED' | 'CANCELLED' | 'TIMED_OUT';
export type DocumentChunkStatus = 'PENDING' | 'EXTRACTING' | 'EXTRACTED' | 'FAILED' | 'CANCELLED';

export interface DocumentRun {
  id: string;
  graphId: string;
  ownerUserId: string;
  clientRequestId: string;
  originalFilename: string;
  mediaType: string;
  documentFormat: DocumentFormat;
  byteSize: number;
  contentSha256: string;
  status: DocumentStatus;
  provider: string;
  model: string;
  baseKnowledgeRevision: number;
  changeSetId: string | null;
  totalChunks: number;
  completedChunks: number;
  failedChunks: number;
  usage: { inputTokens: number; outputTokens: number; totalTokens: number; estimatedCostUsd: number | null };
  cancelRequested: boolean;
  attempt: number;
  errorCode: string | null;
  errorSummary: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface DocumentChunk {
  id: string;
  sequence: number;
  sectionPath: string;
  startOffset: number;
  endOffset: number;
  pageStart: number | null;
  pageEnd: number | null;
  content: string;
  status: DocumentChunkStatus;
  attempt: number;
  errorCode: string | null;
  errorSummary: string | null;
  extraction: { concepts: unknown[]; relations: unknown[]; warnings: string[] };
}

export interface DocumentDetails {
  run: DocumentRun;
  chunks: DocumentChunk[];
  parsedPreview: string;
  aggregateResult: Record<string, unknown>;
  payloadPurged?: boolean;
}

export const activeDocumentStatus = (status: DocumentStatus) =>
  status === 'RECEIVED' || status === 'PARSING' || status === 'CHUNKING' || status === 'EXTRACTING'
  || status === 'NORMALIZING' || status === 'VALIDATING_EVIDENCE';
