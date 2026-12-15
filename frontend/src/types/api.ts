export type ApiStatus =
  | 'success'
  | 'partial_answer'
  | 'insufficient_evidence'
  | 'safety_blocked'
  | 'clarification_required'
  | 'out_of_scope'
  | 'failed'

export type RetrievalMode = 'mix' | 'hybrid' | 'local' | 'global' | 'naive'

export interface ChatHistoryItem {
  role: 'user' | 'assistant'
  content: string
}

/**
 * Result of transcribing one recorded clip.
 *
 * `low_confidence` is set by the backend when the recognised text is too short
 * to be a real question: the ASR service returns a short hallucinated phrase
 * for unusable audio instead of failing, so the UI must not paste it blindly.
 */
export interface TranscriptionResult {
  text: string
  language: string | null
  low_confidence: boolean
}

/**
 * One spoken answer, as returned by `POST /v1/voice/speak`.
 *
 * Long answers are synthesized in several billed segments and stitched into a
 * single clip, so the response carries how many segments it took and whether
 * any of the text was dropped (segment cap, time budget, or a failed call part
 * way through). Without `truncated` the user would only hear an answer stop
 * mid-sentence.
 */
export interface SpeechClip {
  blob: Blob
  segments: number
  truncated: boolean
}

export interface Citation {
  citation_id: string
  document_name: string
  page: number
  chunk_id?: string
  document_id?: string | null
  generation_id?: string | null
  evidence_id?: string | null
}

export interface Claim {
  claim_id: string
  text: string
  citation_ids: string[]
  evidence_ids?: string[]
}

export interface Evidence {
  evidence_id: string
  citation_id?: string | null
  document_name: string
  document_id?: string | null
  page: number
  chunk_id?: string
  generation_id?: string | null
  section_path?: string[]
  excerpt: string
  source_type?: string
  context_role?: string
  supports_claim_ids?: string[]
  completion_reason?: string | null
  relevance_label?: string
}

export interface DocumentSource {
  document_id: string
  document_name: string
  knowledge_base_id: string
  generation_id?: string | null
  document_version: number
  page: number
  page_count?: number | null
  excerpt: string
  page_context: string
  source_available: boolean
  source_url?: string | null
  unavailable_reason?: string | null
}

export interface SuggestedSource {
  document_name: string
  document_id?: string | null
  page: number
  generation_id?: string | null
  excerpt?: string
}

export interface QueryResult {
  request_id: string
  status: ApiStatus
  answer: string
  citations: Citation[]
  claims: Claim[]
  evidence: Evidence[]
  partial_reason?: string | null
  latency_ms: number
  thinking_content?: string | null
  thinking_ms?: number | null
  suggested_sources?: SuggestedSource[]
}

export interface KnowledgeBase {
  id: string
  name: string
  description?: string | null
  status: string
  document_count: number
  active_document_count?: number
  chunk_count?: number
  created_at?: string | null
  updated_at?: string | null
}

export interface KnowledgeBaseDetail extends KnowledgeBase {
  parser_name?: string
  parser_version?: string | null
  chunking_strategy?: string
  embedding_model?: string
  vector_backend?: string
  active_vector_generation?: string | null
  entity_count?: number | null
  relation_count?: number | null
  last_error?: string | null
}

export interface DocumentSummary {
  id: string
  knowledge_base_id: string
  original_file_name: string
  file_hash: string
  file_size: number
  version: number
  status: string
  parse_status: string
  index_status: string
  page_count?: number | null
  parent_chunk_count?: number
  child_chunk_count?: number
  last_error?: string | null
}

export interface UpdateJob {
  job_id: string
  operation: string
  document_id?: string | null
  status: string
  current_stage?: string | null
  retry_count: number
  error_code?: string | null
  sanitized_error_message?: string | null
  created_at?: string | null
  finished_at?: string | null
}

export interface GenerationSummary {
  id: string
  knowledge_base_id: string
  generation: string
  status: string
  backend: string
  created_at?: string | null
  activated_at?: string | null
  last_error?: string | null
}

export interface FeedbackInput {
  request_id: string
  feedback_type: 'helpful' | 'unhelpful'
  feedback_reason?: string
  feedback_comment?: string
}

export interface GraphNode {
  id: string
  label: string
  type: string
  x: number
  y: number
  degree?: number
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  label?: string
}

export interface GraphPayload {
  nodes: GraphNode[]
  edges: GraphEdge[]
  stats: { node_count: number; edge_count: number; mode?: string; query?: string | null }
}

export interface GraphExploreNode {
  id: string
  label: string
  type: string
  x: number
  y: number
  degree: number
  description: string
  color: string
}

export interface GraphExploreEdge {
  id: string
  source: string
  target: string
  label: string
  description: string
  weight: number
}

export interface GraphExploreStats {
  node_count: number
  edge_count: number
  total_node_count: number
  total_edge_count: number
  mode: string
  query?: string | null
  center_node_id?: string | null
}

export interface GraphExplorePayload {
  nodes: GraphExploreNode[]
  edges: GraphExploreEdge[]
  stats: GraphExploreStats
}

export interface ApiErrorShape {
  code: string
  message: string
  retryable: boolean
}

export interface EvaluationGeneration {
  id: string
  generation: string
  status: string
  backend: string
  created_at?: string | null
  activated_at?: string | null
}

export interface EvaluationQuestion {
  id?: string
  question_id?: string
  query?: string
  question?: string
  expects_evidence?: boolean
  answer?: string
  answer_sha256?: string | null
  answer_status?: string
  citation_match?: boolean
  citation_trace?: Array<{ document_name?: string; page?: number; document_id?: string; chunk_id?: string; generation_id?: string }>
  negative_case_passed?: boolean
  trace_complete?: boolean
  trace_id?: string | null
  latency_ms?: number
  failure_reason?: string | null
  [key: string]: unknown
}

export interface EvaluationResult {
  status: string
  passed?: boolean | null
  validation_run_id?: string | null
  finished_at?: string | null
  source?: { artifact_name?: string; schema?: string; path_available?: boolean }
  metrics: Record<string, number | boolean | null>
  gates: Record<string, boolean | null>
  questions: EvaluationQuestion[]
}

export interface EvaluationComparison {
  status: 'comparable' | 'not_comparable'
  reason?: string | null
  metrics: Record<string, number>
  questions: Array<{ id: string; changed: boolean; before: EvaluationQuestion; after: EvaluationQuestion }>
}

export interface EvaluationDashboard {
  knowledge_base: { id: string; name: string; active_generation_id?: string | null }
  active_generation: EvaluationGeneration | null
  comparison_generation: EvaluationGeneration | null
  current: EvaluationResult | null
  comparison: EvaluationComparison
  available_generations: EvaluationGeneration[]
}

export interface OnlineRateMetric {
  numerator: number
  denominator: number
  value: number | null
}

export interface OnlineEvaluationSummary {
  window_days: number
  total_queries: number
  answered_count: number
  insufficient_evidence_count: number
  refused_count: number
  citation_presence_rate: OnlineRateMetric
  empty_evidence_rate: OnlineRateMetric
  refusal_rate: OnlineRateMetric
  feedback_count: number
  helpful_count: number
  unhelpful_count: number
  feedback_coverage_rate: OnlineRateMetric
  negative_feedback_rate: OnlineRateMetric
  latency_sample_count: number
  latency_avg_ms: number | null
  latency_p50_ms: number | null
  latency_p95_ms: number | null
  ai_evaluated_count: number
  ai_failed_count: number
  ai_pass_count: number
  ai_warn_count: number
  ai_fail_count: number
  avg_faithfulness: number | null
  avg_answer_relevance: number | null
  avg_citation_support: number | null
  avg_overall_score: number | null
  sample_rate: number
  judge_model: string
  judge_configured: boolean
}

export interface OnlineEvaluationScore {
  id: string
  status: 'completed' | 'failed' | string
  trigger_mode: 'manual' | 'batch' | 'sampled' | string
  judge_model?: string | null
  faithfulness_score?: number | null
  answer_relevance_score?: number | null
  citation_support_score?: number | null
  overall_score?: number | null
  verdict?: 'pass' | 'warn' | 'fail' | string | null
  rationale?: string | null
  error_message?: string | null
  evaluated_at?: string | null
  updated_at?: string | null
}

export interface FeedbackReviewResult {
  answer_correct?: string | null
  answer_complete?: string | null
  citation_supported?: string | null
  refusal_appropriate?: string | null
  root_cause?: string | null
  review_notes?: string | null
}

export interface FeedbackReviewInput {
  answer_correct?: 'true' | 'false' | 'unknown' | 'not_applicable' | null
  answer_complete?: 'true' | 'false' | 'unknown' | 'not_applicable' | null
  citation_supported?: 'true' | 'false' | 'unknown' | 'not_applicable' | null
  refusal_appropriate?: 'true' | 'false' | 'unknown' | 'not_applicable' | null
  root_cause?:
    | 'retrieval_failure'
    | 'rerank_failure'
    | 'answer_generation_failure'
    | 'citation_failure'
    | 'refusal_failure'
    | 'knowledge_gap'
    | 'question_unclear'
    | 'unknown'
    | null
  review_notes?: string | null
}

export interface OnlineEvaluationRecord {
  id: string
  request_id: string
  trace_id?: string | null
  knowledge_base_id?: string | null
  generation_id?: string | null
  question: string
  answer: string
  answer_status: string
  feedback_type?: string | null
  feedback_reason?: string | null
  feedback_comment?: string | null
  citations: Array<{
    citation_id?: string
    document_name?: string
    source_file?: string
    page?: number
    page_number?: number
    chunk_id?: string
  }>
  retrieved_chunks: Array<{
    chunk_id?: string
    document_name?: string
    page?: number
    initial_rank?: number | null
    reranked_rank?: number | null
    score?: number | null
    content_excerpt?: string
  }>
  latency_ms?: number | null
  created_at?: string | null
  updated_at?: string | null
  review_result: FeedbackReviewResult
  online_evaluation: OnlineEvaluationScore | null
}

export interface OnlineEvaluationListResponse {
  items: OnlineEvaluationRecord[]
  total: number
  offset: number
  limit: number
}

export interface OnlineEvaluationBatchResult {
  requested: number
  evaluated: number
  failed: number
  items: OnlineEvaluationRecord[]
}

export interface AdminAuthStatus {
  password_configured: boolean
  min_password_length: number
}

export interface AdminAuthTokenResult {
  token: string
  expires_in: number
  password_configured?: boolean
}
