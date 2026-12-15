import { t } from '../i18n'
import type {
  AdminAuthStatus,
  AdminAuthTokenResult,
  ApiErrorShape,
  ChatHistoryItem,
  FeedbackInput,
  GraphExplorePayload,
  GraphPayload,
  DocumentSource,
  DocumentSummary,
  GenerationSummary,
  KnowledgeBase,
  KnowledgeBaseDetail,
  QueryResult,
  RetrievalMode,
  SpeechClip,
  TranscriptionResult,
  UpdateJob,
  EvaluationDashboard,
  FeedbackReviewInput,
  FeedbackReviewResult,
  OnlineEvaluationBatchResult,
  OnlineEvaluationListResponse,
  OnlineEvaluationRecord,
  OnlineEvaluationSummary,
} from '../types/api'

export class ApiClientError extends Error {
  readonly code: string
  readonly retryable: boolean
  readonly status: number

  constructor(error: ApiErrorShape, status: number) {
    super(error.message)
    this.name = 'ApiClientError'
    this.code = error.code
    this.retryable = error.retryable
    this.status = status
  }
}

type TokenProvider = () => string | null

export type QueryStreamHandlers = {
  onStage?: (stage: string) => void
  onThinking?: (text: string) => void
  onDelta?: (text: string) => void
  signal?: AbortSignal
  enableThinking?: boolean
  retrievalMode?: RetrievalMode
}

type QueryStreamEvent =
  | { type: 'stage'; stage: string }
  | { type: 'thinking'; text: string }
  | { type: 'delta'; text: string }
  | { type: 'final'; payload: unknown }
  | { type: 'error'; code: string; message: string }

export class ApiClient {
  constructor(
    private readonly baseUrl = '',
    private readonly tokenProvider: TokenProvider = () => null,
  ) {}

  async listKnowledgeBases(): Promise<KnowledgeBase[]> {
    const payload = await this.request<{ items?: KnowledgeBase[] } | KnowledgeBase[]>('/v1/knowledge-bases')
    return Array.isArray(payload) ? payload : payload.items ?? []
  }

  async health(): Promise<{ status: string; service?: string }> {
    return this.request<{ status: string; service?: string }>('/health')
  }

  async queryKnowledgeBase(
    kbId: string,
    question: string,
    history: ChatHistoryItem[],
    options?: { enableThinking?: boolean; retrievalMode?: RetrievalMode },
  ): Promise<QueryResult> {
    const payload: {
      query: string
      history: ChatHistoryItem[]
      enable_thinking?: boolean
      retrieval_mode?: RetrievalMode
    } = { query: question, history }
    if (options?.enableThinking !== undefined) payload.enable_thinking = options.enableThinking
    if (options?.retrievalMode !== undefined) payload.retrieval_mode = options.retrievalMode
    const result = await this.request<QueryResult>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/query`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
    return projectPublicQueryResult(result)
  }

  /**
   * Same query as `queryKnowledgeBase`, delivered as server-sent events.
   *
   * `onDelta` receives an unvalidated preview of the answer. The returned
   * result is the validated payload from the terminal `final` event and must
   * replace whatever the preview showed.
   */
  async queryKnowledgeBaseStream(
    kbId: string,
    question: string,
    history: ChatHistoryItem[],
    handlers: QueryStreamHandlers = {},
  ): Promise<QueryResult> {
    const headers = new Headers({ Accept: 'text/event-stream', 'Content-Type': 'application/json' })
    const token = this.tokenProvider()
    if (token) headers.set('Authorization', `Bearer ${token}`)

    const bodyPayload: {
      query: string
      history: ChatHistoryItem[]
      enable_thinking?: boolean
      retrieval_mode?: RetrievalMode
    } = {
      query: question,
      history,
    }
    if (handlers.enableThinking !== undefined) bodyPayload.enable_thinking = handlers.enableThinking
    if (handlers.retrievalMode !== undefined) bodyPayload.retrieval_mode = handlers.retrievalMode

    let response: Response
    try {
      response = await fetch(`${this.baseUrl}/v1/knowledge-bases/${encodeURIComponent(kbId)}/query/stream`, {
        method: 'POST',
        headers,
        body: JSON.stringify(bodyPayload),
        signal: handlers.signal,
      })
    } catch (error) {
      if (handlers.signal?.aborted) throw error
      throw new ApiClientError({ code: 'network_error', message: t('error.network'), retryable: true }, 0)
    }

    if (!response.ok || !response.body) {
      throw await this.streamError(response)
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let finalPayload: unknown

    try {
      readEvents:
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        let boundary = buffer.indexOf('\n\n')
        while (boundary >= 0) {
          const frame = buffer.slice(0, boundary)
          buffer = buffer.slice(boundary + 2)
          const dataLine = frame.split('\n').find((line) => line.startsWith('data: '))
          if (dataLine) {
            const event = JSON.parse(dataLine.slice(6)) as QueryStreamEvent
            if (event.type === 'delta') handlers.onDelta?.(event.text)
            else if (event.type === 'thinking') handlers.onThinking?.(event.text)
            else if (event.type === 'stage') handlers.onStage?.(event.stage)
            else if (event.type === 'final') {
              finalPayload = event.payload
              break readEvents
            }
            else if (event.type === 'error') {
              throw new ApiClientError({ code: event.code, message: event.message, retryable: true }, response.status)
            }
          }
          boundary = buffer.indexOf('\n\n')
        }
      }
    } finally {
      reader.cancel().catch(() => undefined)
    }

    if (finalPayload === undefined) {
      throw new ApiClientError({ code: 'stream_incomplete', message: t('error.streamIncomplete'), retryable: true }, 0)
    }
    const failure = (finalPayload as { error?: ApiErrorShape }).error
    if (failure) throw new ApiClientError(failure, 200)
    return projectPublicQueryResult(finalPayload as QueryResult)
  }

  private async streamError(response: Response): Promise<ApiClientError> {
    let error: Partial<ApiErrorShape> = {}
    try {
      const body = await response.json() as { code?: string; message?: string; detail?: { code?: string; message?: string } }
      error = body.detail ?? body
    } catch {
      // Never surface raw backend text in the UI.
    }
    return new ApiClientError({
      code: error.code || `http_${response.status}`,
      message: error.message || (response.status >= 500 ? t('error.httpServer') : t('error.httpClient')),
      retryable: response.status === 408 || response.status === 429 || response.status >= 500,
    }, response.status)
  }

  async submitFeedback(input: FeedbackInput): Promise<void> {
    await this.request('/v1/feedback', { method: 'POST', body: JSON.stringify(input) })
  }

  /**
   * Send one recorded clip for transcription.
   *
   * The returned text is meant to be placed in the input box for the user to
   * review, not submitted automatically: misheard industrial terms are costly.
   */
  async transcribeAudio(audio: Blob, durationMs: number): Promise<TranscriptionResult> {
    const form = new FormData()
    const ext = audio.type.includes('webm') ? 'webm' : 'wav'
    form.append('file', audio, `recording.${ext}`)
    form.append('duration_ms', String(Math.round(durationMs)))

    const headers = new Headers()
    const token = this.tokenProvider()
    if (token) headers.set('Authorization', `Bearer ${token}`)

    const response = await fetch(`${this.baseUrl}/v1/voice/transcribe`, {
      method: 'POST',
      headers,
      body: form,
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { code?: string; message?: string }
      throw new ApiClientError(
        {
          code: body.code ?? 'voice_failed',
          message: body.message ?? t('error.voiceTranscribe'),
          retryable: response.status >= 500 || response.status === 429,
        },
        response.status,
      )
    }
    return (await response.json()) as TranscriptionResult
  }

  /** Synthesize spoken audio for one answer and return the clip with its flags. */
  async synthesizeSpeech(text: string): Promise<SpeechClip> {
    const headers = new Headers({ 'Content-Type': 'application/json' })
    const token = this.tokenProvider()
    if (token) headers.set('Authorization', `Bearer ${token}`)

    const response = await fetch(`${this.baseUrl}/v1/voice/speak`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ text }),
    })
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as { code?: string; message?: string }
      throw new ApiClientError(
        {
          code: body.code ?? 'speech_failed',
          message: body.message ?? t('error.voiceSpeak'),
          retryable: response.status >= 500 || response.status === 429,
        },
        response.status,
      )
    }
    // Both headers describe how the clip was built, not what it contains: the
    // segment count is how many calls were billed, and truncated means the text
    // ran past the segment cap or the time budget. A missing header means one
    // whole segment, which is the common case.
    const rawSegments = Number(response.headers.get('X-Voice-Segments'))
    return {
      blob: await response.blob(),
      segments: Number.isInteger(rawSegments) && rawSegments > 0 ? rawSegments : 1,
      truncated: response.headers.get('X-Voice-Truncated') === 'true',
    }
  }

  async getAdminAuthStatus(): Promise<AdminAuthStatus> {
    return this.request<AdminAuthStatus>('/v1/admin/auth/status')
  }

  async setupAdminPassword(password: string, confirmPassword: string): Promise<AdminAuthTokenResult> {
    return this.request<AdminAuthTokenResult>('/v1/admin/auth/setup', {
      method: 'POST',
      body: JSON.stringify({ password, confirm_password: confirmPassword }),
    })
  }

  async loginAdminPassword(password: string): Promise<AdminAuthTokenResult> {
    return this.request<AdminAuthTokenResult>('/v1/admin/auth/login', {
      method: 'POST',
      body: JSON.stringify({ password }),
    })
  }

  async changeAdminPassword(input: {
    currentPassword?: string
    newPassword: string
    confirmPassword: string
  }): Promise<AdminAuthTokenResult> {
    return this.request<AdminAuthTokenResult>('/v1/admin/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({
        current_password: input.currentPassword || null,
        new_password: input.newPassword,
        confirm_password: input.confirmPassword,
      }),
    })
  }

  async logoutAdmin(): Promise<void> {
    await this.request('/v1/admin/auth/logout', { method: 'POST' })
  }

  async verifyAdminAccess(): Promise<void> {
    await this.request('/v1/admin/feedback/metrics')
  }

  async getKnowledgeBase(kbId: string, signal?: AbortSignal): Promise<KnowledgeBaseDetail> {
    return this.request<KnowledgeBaseDetail>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}`, { signal })
  }

  async listDocumentPage(kbId: string, offset: number, limit: number, signal?: AbortSignal): Promise<{
    items: DocumentSummary[]
    total: number
    offset: number
  }> {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit) })
    return this.request<{ items: DocumentSummary[]; total: number; offset: number }>(
      `/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents?${params.toString()}`, { signal },
    )
  }

  async listDocuments(kbId: string): Promise<DocumentSummary[]> {
    const payload = await this.request<{ items?: DocumentSummary[] }>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents`)
    return payload.items ?? []
  }

  async uploadDocument(kbId: string, file: File): Promise<unknown> {
    const body = new FormData(); body.append('file', file)
    return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents`, { method: 'POST', body })
  }

  async getDocument(kbId: string, documentId: string): Promise<DocumentSummary> {
    return this.request<DocumentSummary>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(documentId)}`)
  }

  async getDocumentSource(input: {
    kbId: string
    documentId: string
    page: number
    generationId?: string | null
    evidenceId?: string | null
    excerpt?: string
    signal?: AbortSignal
  }): Promise<DocumentSource> {
    const params = new URLSearchParams({ page: String(input.page) })
    if (input.generationId) params.set('generation_id', input.generationId)
    if (input.evidenceId) params.set('evidence_id', input.evidenceId)
    if (input.excerpt) params.set('excerpt', input.excerpt)
    return this.request<DocumentSource>(
      `/v1/knowledge-bases/${encodeURIComponent(input.kbId)}/documents/${encodeURIComponent(input.documentId)}/source?${params.toString()}`,
      { signal: input.signal },
    )
  }

  async replaceDocument(kbId: string, documentId: string, file: File): Promise<unknown> {
    const body = new FormData(); body.append('file', file)
    return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(documentId)}`, { method: 'PUT', body })
  }

  async deleteDocument(kbId: string, documentId: string): Promise<unknown> {
    return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/documents/${encodeURIComponent(documentId)}`, { method: 'DELETE' })
  }

  async listUpdateJobs(kbId: string): Promise<UpdateJob[]> {
    const payload = await this.request<{ items?: UpdateJob[] }>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/update-jobs`)
    return payload.items ?? []
  }

  async listGenerations(kbId: string): Promise<GenerationSummary[]> {
    return this.request<GenerationSummary[]>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/generations`)
  }

  async validateGeneration(kbId: string, generationId: string): Promise<unknown> { return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/generations/${encodeURIComponent(generationId)}/validate`, { method: 'POST' }) }
  async promoteGeneration(kbId: string, generationId: string): Promise<unknown> { return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/generations/${encodeURIComponent(generationId)}/promote`, { method: 'POST' }) }
  async rollbackGeneration(kbId: string, generationId: string): Promise<unknown> { return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/generations/${encodeURIComponent(generationId)}/rollback`, { method: 'POST' }) }
  async diffGeneration(kbId: string, generationId: string): Promise<unknown> { return this.request(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/generations/${encodeURIComponent(generationId)}/diff`) }

  async getEvaluationDashboard(kbId: string, generationId?: string, compareGenerationId?: string): Promise<EvaluationDashboard> {
    const params = new URLSearchParams()
    if (generationId) params.set('generation_id', generationId)
    if (compareGenerationId) params.set('compare_generation_id', compareGenerationId)
    const suffix = params.toString() ? `?${params.toString()}` : ''
    return this.request<EvaluationDashboard>(`/v1/admin/evaluation/knowledge-bases/${encodeURIComponent(kbId)}${suffix}`)
  }

  async getOnlineEvaluationSummary(kbId?: string | null, generationId?: string | null, days = 30): Promise<OnlineEvaluationSummary> {
    const params = new URLSearchParams({ days: String(days) })
    if (kbId) params.set('knowledge_base_id', kbId)
    if (generationId) params.set('generation_id', generationId)
    return this.request<OnlineEvaluationSummary>(`/v1/admin/evaluation/online/summary?${params.toString()}`)
  }

  async listOnlineEvaluationRecords(input: {
    knowledgeBaseId?: string | null
    generationId?: string | null
    answerStatus?: string
    feedbackType?: string
    evalStatus?: string
    verdict?: string
    days?: number
    offset?: number
    limit?: number
  } = {}): Promise<OnlineEvaluationListResponse> {
    const params = new URLSearchParams()
    if (input.knowledgeBaseId) params.set('knowledge_base_id', input.knowledgeBaseId)
    if (input.generationId) params.set('generation_id', input.generationId)
    if (input.answerStatus) params.set('answer_status', input.answerStatus)
    if (input.feedbackType) params.set('feedback_type', input.feedbackType)
    if (input.evalStatus) params.set('eval_status', input.evalStatus)
    if (input.verdict) params.set('verdict', input.verdict)
    if (input.days !== undefined) params.set('days', String(input.days))
    if (input.offset !== undefined) params.set('offset', String(input.offset))
    if (input.limit !== undefined) params.set('limit', String(input.limit))
    const suffix = params.toString() ? `?${params.toString()}` : ''
    return this.request<OnlineEvaluationListResponse>(`/v1/admin/evaluation/online/records${suffix}`)
  }

  async evaluateOnlineRecord(recordId: string, force = false): Promise<OnlineEvaluationRecord> {
    return this.request<OnlineEvaluationRecord>(`/v1/admin/evaluation/online/records/${encodeURIComponent(recordId)}/evaluate`, {
      method: 'POST',
      body: JSON.stringify({ force }),
    })
  }

  async evaluateOnlineBatch(input: {
    knowledge_base_id?: string | null
    generation_id?: string | null
    feedback_type?: string | null
    limit?: number
    only_unscored?: boolean
  }): Promise<OnlineEvaluationBatchResult> {
    return this.request<OnlineEvaluationBatchResult>('/v1/admin/evaluation/online/evaluate-batch', {
      method: 'POST',
      body: JSON.stringify(input),
    })
  }

  async submitFeedbackReview(recordId: string, input: FeedbackReviewInput): Promise<{ id: string; review_result: FeedbackReviewResult }> {
    return this.request<{ id: string; review_result: FeedbackReviewResult }>(
      `/v1/admin/feedback/${encodeURIComponent(recordId)}/review`,
      { method: 'PATCH', body: JSON.stringify(input) },
    )
  }

  async getGraphOverview(kbId: string, limit = 50): Promise<GraphPayload> {
    return this.request<GraphPayload>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/graph/overview?limit=${limit}`)
  }

  async getGraphNeighborhood(kbId: string, query: string, hops: 1 | 2): Promise<GraphPayload> {
    return this.request<GraphPayload>(`/v1/knowledge-bases/${encodeURIComponent(kbId)}/graph/neighborhood?query=${encodeURIComponent(query)}&hops=${hops}`)
  }

  async exploreGraph(
    kbId: string,
    options: { query?: string; hops?: 1 | 2; limit?: number; signal?: AbortSignal } = {},
  ): Promise<GraphExplorePayload> {
    const params = new URLSearchParams()
    if (options.query) {
      params.set('query', options.query)
      params.set('hops', String(options.hops ?? 1))
    } else if (options.limit !== undefined) {
      params.set('limit', String(options.limit))
    }
    const suffix = params.toString() ? `?${params.toString()}` : ''
    return this.request<GraphExplorePayload>(
      `/v1/knowledge-bases/${encodeURIComponent(kbId)}/graph/explore${suffix}`,
      { signal: options.signal },
    )
  }

  async request<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers)
    headers.set('Accept', 'application/json')
    if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
    const token = this.tokenProvider()
    if (token) headers.set('Authorization', `Bearer ${token}`)

    let response: Response
    try {
      response = await fetch(`${this.baseUrl}${path}`, { ...init, headers })
    } catch {
      throw new ApiClientError({ code: 'network_error', message: t('error.network'), retryable: true }, 0)
    }

    if (!response.ok) {
      let error: Partial<ApiErrorShape> = {}
      try {
        const body = await response.json() as { code?: string; message?: string; detail?: { code?: string; message?: string } }
        error = body.detail ?? body
      } catch {
        // Deliberately ignore non-JSON bodies so raw backend text cannot reach the UI.
      }
      throw new ApiClientError({
        code: error.code || `http_${response.status}`,
        message: error.message || (response.status >= 500 ? t('error.httpServer') : t('error.httpClient')),
        retryable: response.status === 408 || response.status === 429 || response.status >= 500,
      }, response.status)
    }

    if (response.status === 204) return undefined as T
    return await response.json() as T
  }
}

export const apiClient = new ApiClient(import.meta.env.VITE_API_BASE_URL ?? '')

function projectPublicQueryResult(result: QueryResult): QueryResult {
  const suggested_sources = Array.isArray(result.suggested_sources)
    ? result.suggested_sources.map(({ document_name, document_id, page, generation_id, excerpt }) => ({
        document_name,
        document_id,
        page,
        generation_id,
        excerpt: excerpt ?? '',
      }))
    : undefined
  return {
    request_id: result.request_id,
    status: result.status,
    answer: result.answer,
    citations: result.citations.map(({ citation_id, document_name, page, document_id, generation_id, evidence_id }) => ({ citation_id, document_name, page, document_id, generation_id, evidence_id })),
    claims: result.claims.map(({ claim_id, text, citation_ids, evidence_ids }) => ({ claim_id, text, citation_ids, evidence_ids })),
    evidence: result.evidence.map(({ evidence_id, citation_id, document_name, document_id, page, generation_id, section_path, excerpt, relevance_label }) => ({ evidence_id, citation_id, document_name, document_id, page, generation_id, section_path, excerpt, relevance_label })),
    partial_reason: result.partial_reason,
    latency_ms: result.latency_ms,
    ...(result.thinking_content !== undefined ? { thinking_content: result.thinking_content } : {}),
    ...(result.thinking_ms !== undefined ? { thinking_ms: result.thinking_ms } : {}),
    ...(suggested_sources && suggested_sources.length ? { suggested_sources } : {}),
  }
}
