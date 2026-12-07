import { computed, ref } from 'vue'
import en from './en'
import zh, { type MessageKey } from './zh'

export type Locale = 'zh' | 'en'
export type { MessageKey }

const STORAGE_KEY = 'ira-locale'
const dictionaries: Record<Locale, Record<MessageKey, string>> = { zh, en }

export const locale = ref<Locale>('zh')
export const isEnglish = computed(() => locale.value === 'en')

export function t(key: MessageKey, params?: Record<string, string | number>): string {
  const dict = dictionaries[locale.value] ?? zh
  let template = dict[key] ?? zh[key] ?? key
  if (!params) return template
  for (const [k, v] of Object.entries(params)) {
    template = template.replaceAll(`{${k}}`, String(v))
  }
  return template
}

function syncDocumentMeta(next: Locale) {
  if (typeof document === 'undefined') return
  document.documentElement.lang = next === 'en' ? 'en' : 'zh-CN'
  document.title = dictionaries[next]['app.documentTitle']
}

export function setLocale(next: Locale) {
  const normalized: Locale = next === 'en' ? 'en' : 'zh'
  locale.value = normalized
  syncDocumentMeta(normalized)
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, normalized)
  } catch {
    // Ignore storage failures in restricted contexts
  }
}

export function initLocale(): Locale {
  let resolved: Locale = 'zh'
  try {
    const saved = globalThis.localStorage?.getItem(STORAGE_KEY)
    if (saved === 'en' || saved === 'zh') resolved = saved
  } catch {
    // Ignore storage read failures
  }
  locale.value = resolved
  syncDocumentMeta(resolved)
  return resolved
}

export function useI18n() {
  return { locale, isEnglish, t, setLocale }
}

const GRAPH_TYPE_EN: Record<string, string> = {
  设备: 'Device',
  概念: 'Concept',
  内容: 'Content',
  位置: 'Location',
  自然对象: 'Natural Object',
  组织: 'Organization',
  方法: 'Method',
  事件: 'Event',
  人员: 'Person',
  数据: 'Data',
  其他: 'Other',
  部件: 'Component',
  症状: 'Symptom',
  过程: 'Process',
  流程: 'Procedure',
  参数: 'Parameter',
  材料: 'Material',
  文档: 'Document',
  未知: 'Unknown',
}

export function translateGraphType(rawType: string): string {
  if (locale.value !== 'en') return rawType
  const inferred = rawType.endsWith('(推断)')
  const base = inferred ? rawType.slice(0, -4) : rawType
  const mapped = GRAPH_TYPE_EN[base] ?? base
  return inferred ? `${mapped} (Inferred)` : mapped
}
