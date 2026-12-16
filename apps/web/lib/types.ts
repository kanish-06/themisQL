export type ConfigMode = "c0" | "c1" | "c2" | "c3";

export type PipelineStatus =
  | "answered"
  | "needs_clarification"
  | "rejected_unsafe"
  | "out_of_scope"
  | "rejected_cost"
  | "error"
  | (string & {});

export interface AttemptResponse {
  attempt_number: number;
  prompt_hash: string;
  raw_sql: string | null;
  validated_sql: string | null;
  failure_class: string | null;
  sanitized_error: string | null;
  guardrail_report: Record<string, unknown> | null;
  latency_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  sql_fingerprint: string | null;
  security_event: boolean;
  llm_latency_ms: number | null;
  execution_latency_ms: number | null;
}

export interface EventResponse {
  seq: number;
  from_state: string | null;
  to_state: string;
  attempt_number: number | null;
  detail: string;
  security_event: boolean;
  payload: Record<string, unknown>;
  occurred_at: string;
}

export interface StreamTransitionEvent extends EventResponse {
  request_id?: string;
}

export interface StreamError {
  code: string;
  message: string;
}

export interface GroundingIssue {
  kind: string;
  claim: string;
  message: string;
}

export interface GroundingResponse {
  checked: boolean;
  passed: boolean;
  summary_retained: boolean;
  numbers_checked: number;
  entities_checked: number;
  issues: GroundingIssue[];
  reason: string;
}

export interface MetricResponse {
  id: string;
  name: string;
  match_type: string;
  matched_term: string;
  status: string;
  description: string;
  grain: string;
  expression: string;
  canonical_filters: string[];
  allowed_dimensions: string[];
  caveats: string | null;
}

export interface EntityBindingResponse {
  entity_type: string;
  name: string;
  canonical_name: string;
  match_type: string;
  matched_term: string;
}

export interface AmbiguityResponse {
  term: string;
  candidates: string[];
  reason: string;
}

export interface FewShotExampleResponse {
  id: string;
  question: string;
  sql: string;
  matched_metrics: string[];
  matched_entities: string[];
  tags: string[];
  difficulty: string;
}

export interface MetricBindingsResponse {
  metrics: MetricResponse[];
  entities: EntityBindingResponse[];
  ambiguities: AmbiguityResponse[];
  required_filters: string[];
  default_exclusions: string[];
  join_grain: string | null;
  top_k_examples: FewShotExampleResponse[];
}

export interface ClarificationOptionResponse {
  label: string;
  value: string;
}

export interface ClarificationResponse {
  message: string;
  options: ClarificationOptionResponse[];
}

export interface Provenance {
  config: string;
  schema_mode: string;
  schema_fingerprint: string;
  prompt_hash: string;
  model: string;
  base_url_host: string;
  statement_timeout: string;
  max_rows: number;
  validated_sql: string | null;
  tables_used: string[];
  metric_bindings: MetricBindingsResponse | null;
  assumptions: string[];
  warnings: string[];
  explain_summary: Record<string, unknown> | null;
  attempts_used: number;
  audit_id: string | null;
  replay_endpoint: string | null;
  guardrail_report: Record<string, unknown> | null;
  row_encoding: string;
  executor_safety: string;
}

export interface AskResponse {
  status: PipelineStatus;
  question: string;
  sql: string | null;
  tables_used: string[];
  assumptions: string[];
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  latency_ms: number | null;
  llm_latency_ms: number | null;
  execution_latency_ms: number | null;
  error: string | null;
  error_code: string | null;
  summary: string | null;
  grounding: GroundingResponse | null;
  clarification: ClarificationResponse | null;
  provenance: Provenance | null;
  request_id: string | null;
  terminal_state: string | null;
  attempts: AttemptResponse[];
  events: EventResponse[];
  warnings: string[];
}

export interface ReplayRequest {
  max_rows?: number;
  statement_timeout?: string;
}

export interface ReplayResponse {
  replayed: boolean;
  reason: string;
  request_id: string | null;
  audit_id: string | null;
  columns: string[];
  rows: unknown[][];
  truncated: boolean;
  row_count: number;
  execution_latency_ms: number | null;
  schema_fingerprint_matches: boolean | null;
  validated_sql: string | null;
  error: string | null;
  summary: string | null;
  grounding: GroundingResponse | null;
  warnings: string[];
}

export interface AskRequest {
  question: string;
  config?: ConfigMode;
}
