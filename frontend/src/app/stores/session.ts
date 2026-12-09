import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import type { ApiStatus, KnowledgeBase, QueryResult, RetrievalMode } from '../../types/api'

export interface UserMessage {
  id: string
  role: 'user'
  content: string
  createdAt: string
}

export interface AssistantMessage {
  id: string
  role: 'assistant'
  question: string
  result: QueryResult
  createdAt: string
  feedbackSubmitted?: boolean
  stopped?: boolean
}

export type ChatMessage = UserMessage | AssistantMessage

const ADMIN_SESSION_STORAGE_KEY = 'ira-admin-session'

function readPersistedAdminToken(): string | null {
  try {
    const raw = globalThis.sessionStorage?.getItem(ADMIN_SESSION_STORAGE_KEY)
    return raw && raw.trim() ? raw : null
  } catch {
    return null
  }
}

export const useSessionStore = defineStore('session', () => {
  const initialAdminToken = readPersistedAdminToken()
  const activeKnowledgeBaseId = ref<string | null>(null)
  const knowledgeBases = ref<KnowledgeBase[]>([])
  const apiReachability = ref<'unknown' | 'loading' | 'available' | 'unavailable'>('unknown')
  const knowledgeBaseListState = ref<'loading' | 'success' | 'empty' | 'error'>('loading')
  const knowledgeBaseError = ref('')
  const role = ref<'user' | 'admin'>(initialAdminToken ? 'admin' : 'user')
  const adminToken = ref<string | null>(initialAdminToken)
  const messages = ref<ChatMessage[]>([])
  const chatStatus = ref<'idle' | 'loading' | 'error'>('idle')
  const enableThinking = ref(false)
  const retrievalMode = ref<RetrievalMode>('mix')

  const hasAdminAccess = computed(() => role.value === 'admin' && Boolean(adminToken.value))
  const activeKnowledgeBase = computed(() => knowledgeBases.value.find((kb) => kb.id === activeKnowledgeBaseId.value) ?? null)
  const activeKnowledgeBaseState = computed<'loading' | 'ready' | 'empty' | 'not_ready' | 'error'>(() => {
    if (knowledgeBaseListState.value === 'loading') return 'loading'
    if (knowledgeBaseListState.value === 'error' || apiReachability.value === 'unavailable') return 'error'
    if (knowledgeBaseListState.value === 'empty' || !activeKnowledgeBase.value) return 'empty'
    const kb = activeKnowledgeBase.value
    if (kb.status !== 'ready' || (kb.active_document_count ?? kb.document_count) < 1) return 'not_ready'
    return 'ready'
  })
  const canQueryActiveKnowledgeBase = computed(() => apiReachability.value === 'available' && activeKnowledgeBaseState.value === 'ready')

  function setReadiness(input: {
    apiReachability?: 'unknown' | 'loading' | 'available' | 'unavailable'
    knowledgeBaseListState?: 'loading' | 'success' | 'empty' | 'error'
    knowledgeBaseError?: string
    knowledgeBases?: KnowledgeBase[]
  }) {
    if (input.apiReachability) apiReachability.value = input.apiReachability
    if (input.knowledgeBaseListState) knowledgeBaseListState.value = input.knowledgeBaseListState
    if (input.knowledgeBaseError !== undefined) knowledgeBaseError.value = input.knowledgeBaseError
    if (input.knowledgeBases) knowledgeBases.value = input.knowledgeBases
  }

  function enterAdminMode(token: string, options?: { persist?: boolean }) {
    adminToken.value = token
    role.value = 'admin'
    if (options?.persist) {
      try {
        globalThis.sessionStorage?.setItem(ADMIN_SESSION_STORAGE_KEY, token)
      } catch {
        // 隐私模式或禁用存储时降级为仅内存保留
      }
    }
  }

  function leaveAdminMode() {
    adminToken.value = null
    role.value = 'user'
    try {
      globalThis.sessionStorage?.removeItem(ADMIN_SESSION_STORAGE_KEY)
    } catch {
      // 忽略存储清理异常
    }
  }

  function selectKnowledgeBase(id: string) {
    activeKnowledgeBaseId.value = id
  }

  function clearChat() {
    messages.value = []
    chatStatus.value = 'idle'
  }

  function addUserMessage(content: string): UserMessage {
    const message: UserMessage = { id: makeId(), role: 'user', content, createdAt: new Date().toISOString() }
    messages.value.push(message)
    return message
  }

  function addAssistantMessage(question: string, result: QueryResult, options?: { id: string; stopped?: boolean }): AssistantMessage {
    const message: AssistantMessage = { id: options?.id ?? makeId(), role: 'assistant', question, result, createdAt: new Date().toISOString(), stopped: options?.stopped }
    messages.value.push(message)
    return message
  }

  function markFeedbackSubmitted(messageId: string) {
    const message = messages.value.find((item): item is AssistantMessage => item.id === messageId && item.role === 'assistant')
    if (message) message.feedbackSubmitted = true
  }

  function historyForQuery(): { role: 'user' | 'assistant'; content: string }[] {
    return messages.value
      .filter((message) => message.role === 'user' || message.result.status !== ('failed' as ApiStatus))
      .slice(-6)
      .map((message) => ({ role: message.role, content: message.role === 'user' ? message.content : message.result.answer }))
  }

  return { activeKnowledgeBaseId, knowledgeBases, apiReachability, knowledgeBaseListState, knowledgeBaseError, activeKnowledgeBase, activeKnowledgeBaseState, canQueryActiveKnowledgeBase, role, adminToken, messages, chatStatus, enableThinking, retrievalMode, hasAdminAccess, setReadiness, enterAdminMode, leaveAdminMode, selectKnowledgeBase, clearChat, addUserMessage, addAssistantMessage, markFeedbackSubmitted, historyForQuery }
})

function makeId() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`
}
