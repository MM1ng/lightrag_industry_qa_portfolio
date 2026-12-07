import { onScopeDispose, shallowRef, watch } from 'vue'
import { ApiClientError, apiClient } from '../api/client'
import { extractAnswerPreview } from '../api/streamPreview'
import { useSessionStore } from '../app/stores/session'
import { t } from '../i18n'
import type { QueryResult } from '../types/api'

export interface PendingAnswer {
  id: string
  role: 'pending'
  stage: 'retrieving' | 'generating'
  text: string
}

const PREVIEW_FRAME_MS = 26

export function useChatAnswerStream() {
  const session = useSessionStore()
  const pending = shallowRef<PendingAnswer | null>(null)
  let controller: AbortController | null = null
  let currentQuestion = ''
  let buffer = ''
  let frame: number | undefined
  let lastPaint = 0

  function updateProgress(update: Partial<Pick<PendingAnswer, 'text' | 'stage'>>) {
    if (pending.value) pending.value = { ...pending.value, ...update }
  }

  function paintPreview(time: number) {
    frame = undefined
    const current = pending.value
    if (!current) return
    if (time - lastPaint < PREVIEW_FRAME_MS) {
      frame = requestAnimationFrame(paintPreview)
      return
    }

    const target = extractAnswerPreview(buffer)
    const next = target.startsWith(current.text) ? current.text : ''
    const remaining = Array.from(target.slice(next.length))
    if (!remaining.length) return
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    // Large batches catch up in a few frames while small batches remain readable.
    const count = reducedMotion ? remaining.length : Math.max(2, Math.ceil(remaining.length / 3))
    lastPaint = time
    updateProgress({ text: next + remaining.slice(0, count).join('') })
    if (remaining.length > count) frame = requestAnimationFrame(paintPreview)
  }

  function finish() {
    if (frame !== undefined) cancelAnimationFrame(frame)
    frame = undefined
    buffer = ''
    lastPaint = 0
    controller = null
    pending.value = null
    session.chatStatus = 'idle'
  }

  function cancel() {
    if (!controller) return
    controller.abort()
    finish()
  }

  function incomplete(answer: string): QueryResult {
    return { request_id: '', status: 'failed', answer, citations: [], claims: [], evidence: [], latency_ms: 0 }
  }

  function stopAnswer() {
    if (!pending.value) return
    session.addAssistantMessage(currentQuestion, incomplete(''), { id: pending.value.id, stopped: true })
    cancel()
  }

  async function submitAnswer(kbId: string, question: string) {
    if (controller) return
    const history = session.historyForQuery()
    const userMessage = session.addUserMessage(question)
    const id = `${userMessage.id}-answer`
    const request = new AbortController()
    controller = request
    currentQuestion = question
    pending.value = { id, role: 'pending', stage: 'retrieving', text: '' }
    session.chatStatus = 'loading'

    try {
      const answer = await apiClient.queryKnowledgeBaseStream(kbId, question, history, {
        signal: request.signal,
        enableThinking: session.enableThinking,
        retrievalMode: session.retrievalMode,
        onStage(stage) {
          if (controller === request && stage === 'generating') updateProgress({ stage })
        },
        onDelta(text) {
          if (controller !== request) return
          buffer += text
          if (frame === undefined) frame = requestAnimationFrame(paintPreview)
        },
      })
      if (controller === request) session.addAssistantMessage(question, answer, { id })
    } catch (cause) {
      if (controller !== request) return
      const message = cause instanceof ApiClientError ? cause.message : t('chat.streamErrorFallback')
      session.addAssistantMessage(question, incomplete(message), { id })
    } finally {
      if (controller === request) finish()
    }
  }

  watch(() => session.activeKnowledgeBaseId, cancel, { flush: 'sync' })
  watch(() => session.messages, cancel, { flush: 'sync' })
  onScopeDispose(cancel)

  return { pending, submitAnswer, stopAnswer }
}
