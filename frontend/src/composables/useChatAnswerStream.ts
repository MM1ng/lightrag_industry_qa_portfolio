import { onScopeDispose, shallowRef, watch } from 'vue'
import { ApiClientError, apiClient } from '../api/client'
import { extractAnswerPreview } from '../api/streamPreview'
import { useSessionStore } from '../app/stores/session'
import { t } from '../i18n'
import type { QueryResult } from '../types/api'

export interface PendingAnswer {
  id: string
  role: 'pending'
  stage: 'retrieving' | 'thinking' | 'generating'
  text: string
  thinkingText: string
  thinkingDurationMs?: number
  /** 发起请求的 performance.now() 时间 */
  startedAt?: number
  /** 各阶段首次出现的 performance.now() 时间，用于展示真实步骤耗时 */
  stageMarks?: Partial<Record<'retrieving' | 'thinking' | 'generating', number>>
}

const PREVIEW_FRAME_MS = 26

export function useChatAnswerStream() {
  const session = useSessionStore()
  const pending = shallowRef<PendingAnswer | null>(null)
  let controller: AbortController | null = null
  let currentQuestion = ''
  let buffer = ''
  let thinkingBuffer = ''
  let thinkingStartedAt: number | null = null
  let thinkingFrozenMs: number | undefined
  let frame: number | undefined
  let lastPaint = 0

  function updateProgress(update: Partial<Pick<PendingAnswer, 'text' | 'stage' | 'thinkingText' | 'thinkingDurationMs'>>) {
    if (pending.value) pending.value = { ...pending.value, ...update }
  }

  function markStage(stage: 'retrieving' | 'thinking' | 'generating') {
    const current = pending.value
    if (!current || current.stageMarks?.[stage] !== undefined) return
    pending.value = { ...current, stageMarks: { ...current.stageMarks, [stage]: performance.now() } }
  }

  function paintPreview(time: number) {
    frame = undefined
    const current = pending.value
    if (!current) return
    if (time - lastPaint < PREVIEW_FRAME_MS) {
      frame = requestAnimationFrame(paintPreview)
      return
    }

    const thinkingUpdate: Partial<Pick<PendingAnswer, 'thinkingText' | 'thinkingDurationMs'>> = {}
    if (thinkingBuffer !== current.thinkingText) {
      thinkingUpdate.thinkingText = thinkingBuffer
    }
    if (thinkingStartedAt !== null) {
      thinkingUpdate.thinkingDurationMs = thinkingFrozenMs ?? Math.max(0, Math.round(performance.now() - thinkingStartedAt))
    }

    const target = extractAnswerPreview(buffer)
    const next = target.startsWith(current.text) ? current.text : ''
    const remaining = Array.from(target.slice(next.length))
    lastPaint = time
    if (!remaining.length) {
      if (Object.keys(thinkingUpdate).length) updateProgress(thinkingUpdate)
      return
    }
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    // Large batches catch up in a few frames while small batches remain readable.
    const count = reducedMotion ? remaining.length : Math.max(2, Math.ceil(remaining.length / 3))
    updateProgress({ ...thinkingUpdate, text: next + remaining.slice(0, count).join('') })
    if (remaining.length > count) frame = requestAnimationFrame(paintPreview)
  }

  function finish() {
    if (frame !== undefined) cancelAnimationFrame(frame)
    frame = undefined
    buffer = ''
    thinkingBuffer = ''
    thinkingStartedAt = null
    thinkingFrozenMs = undefined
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
    const trimmedThinking = thinkingBuffer.trim()
    return {
      request_id: '',
      status: 'failed',
      answer,
      citations: [],
      claims: [],
      evidence: [],
      latency_ms: 0,
      ...(trimmedThinking ? { thinking_content: trimmedThinking, thinking_ms: thinkingFrozenMs } : {}),
    }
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
    thinkingBuffer = ''
    thinkingStartedAt = null
    thinkingFrozenMs = undefined
    const startedAt = performance.now()
    pending.value = { id, role: 'pending', stage: 'retrieving', text: '', thinkingText: '', startedAt, stageMarks: { retrieving: startedAt } }
    session.chatStatus = 'loading'

    try {
      const answer = await apiClient.queryKnowledgeBaseStream(kbId, question, history, {
        signal: request.signal,
        enableThinking: session.enableThinking,
        retrievalMode: session.retrievalMode,
        onStage(stage) {
          if (controller !== request) return
          if (stage === 'thinking') {
            if (thinkingStartedAt === null) thinkingStartedAt = performance.now()
            markStage('thinking')
            updateProgress({ stage })
          } else if (stage === 'generating') {
            markStage('generating')
            if (thinkingStartedAt !== null && thinkingFrozenMs === undefined) {
              thinkingFrozenMs = Math.max(0, Math.round(performance.now() - thinkingStartedAt))
            }
            updateProgress({
              stage,
              ...(thinkingBuffer ? { thinkingText: thinkingBuffer, thinkingDurationMs: thinkingFrozenMs } : {}),
            })
          }
        },
        onThinking(text) {
          if (controller !== request) return
          if (thinkingStartedAt === null) thinkingStartedAt = performance.now()
          markStage('thinking')
          thinkingBuffer += text
          if (frame === undefined) frame = requestAnimationFrame(paintPreview)
        },
        onDelta(text) {
          if (controller !== request) return
          markStage('generating')
          if (thinkingStartedAt !== null && thinkingFrozenMs === undefined) {
            thinkingFrozenMs = Math.max(0, Math.round(performance.now() - thinkingStartedAt))
          }
          buffer += text
          if (frame === undefined) frame = requestAnimationFrame(paintPreview)
        },
      })
      if (controller === request) {
        const trimmedThinking = thinkingBuffer.trim()
        const enriched: QueryResult = answer.thinking_content
          ? answer
          : trimmedThinking
            ? {
                ...answer,
                thinking_content: trimmedThinking,
                thinking_ms: answer.thinking_ms ?? thinkingFrozenMs,
              }
            : answer
        session.addAssistantMessage(question, enriched, { id })
      }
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
