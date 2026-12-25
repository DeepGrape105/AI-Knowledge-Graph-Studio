/** V1 API contract. No React Flow state or Legacy JSON is stored here. */
export interface DomainGraph {
  id: string;
  title: string;
  boxState: 'DRAFT' | 'BRAINSTORM' | 'RECYCLED';
  knowledgeRevision: number;
  annotationRevision: number;
  viewRevision: number;
}

export interface Concept {
  id: string;
  label: string;
  definition: string | null;
  disambiguation: string | null;
  entityVersion: number;
}

export interface Relation {
  id: string;
  sourceConceptId: string;
  targetConceptId: string;
  label: string;
  category: string;
  entityVersion: number;
}

export interface ConceptPosition {
  conceptId: string;
  x: number;
  y: number;
  manuallyPositioned: boolean;
}

export interface GraphSnapshot {
  graph: DomainGraph;
  concepts: Concept[];
  relations: Relation[];
  defaultViewId: string | null;
  positions: ConceptPosition[];
  view: {
    id: string;
    layoutDirection: 'LR' | 'TB';
    collapsedConceptIds: string[];
    filterSpec: Record<string, unknown>;
  } | null;
}

export interface ProjectionOptions {
  collapsedConceptIds?: ReadonlySet<string>;
  focusConceptId?: string | null;
  filterConceptIds?: ReadonlySet<string> | null;
  editable?: boolean;
  onToggleCollapse?: (id: string) => void;
  onSelectRelation?: (id: string) => void;
  priorPositions?: ReadonlyMap<string, { x: number; y: number }>;
}
