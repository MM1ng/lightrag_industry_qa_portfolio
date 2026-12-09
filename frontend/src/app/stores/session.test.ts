import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from './session'

beforeEach(() => {
  setActivePinia(createPinia())
  globalThis.sessionStorage?.clear()
})

describe('session store', () => {
  it('enters and leaves admin mode without persistence by default', () => {
    const store = useSessionStore()
    store.enterAdminMode('secret')
    expect(store.hasAdminAccess).toBe(true)
    expect(store.adminToken).toBe('secret')
    expect(globalThis.sessionStorage?.getItem('ira-admin-session')).toBeNull()
    store.leaveAdminMode()
    expect(store.hasAdminAccess).toBe(false)
    expect(store.adminToken).toBeNull()
  })

  it('persists admin session token in sessionStorage when requested and clears on leave', () => {
    const store = useSessionStore()
    store.enterAdminMode('adm_s1.persisted', { persist: true })
    expect(globalThis.sessionStorage?.getItem('ira-admin-session')).toBe('adm_s1.persisted')
    store.leaveAdminMode()
    expect(globalThis.sessionStorage?.getItem('ira-admin-session')).toBeNull()
  })

  it('clears messages while preserving the selected knowledge base', () => {
    const store = useSessionStore()
    store.selectKnowledgeBase('kb-1')
    store.addUserMessage('如何停机？')
    store.clearChat()
    expect(store.messages).toHaveLength(0)
    expect(store.activeKnowledgeBaseId).toBe('kb-1')
  })
})
