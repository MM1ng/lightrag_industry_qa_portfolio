// Kept as a shared setup hook for browser-like tests. Vue Test Utils does not
// expose a global cleanup helper; each test owns the wrapper it creates.
import { beforeEach } from 'vitest'
import { setLocale } from './i18n'

beforeEach(() => {
  try {
    globalThis.localStorage?.removeItem('ira-locale')
  } catch {
    // Ignore restricted localStorage in tests
  }
  setLocale('zh')
})
