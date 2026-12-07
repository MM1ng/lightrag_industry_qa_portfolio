import { describe, expect, it } from 'vitest'
import en from './en'
import zh from './zh'
import { initLocale, locale, setLocale, t, translateGraphType } from './index'

describe('i18n dictionaries and helpers', () => {
  it('keeps zh and en dictionaries completely aligned with non-empty strings', () => {
    const zhKeys = Object.keys(zh).sort()
    const enKeys = Object.keys(en).sort()

    expect(enKeys).toEqual(zhKeys)
    for (const key of zhKeys) {
      const k = key as keyof typeof zh
      expect(zh[k].trim().length, `zh[${key}] should not be empty`).toBeGreaterThan(0)
      expect(en[k].trim().length, `en[${key}] should not be empty`).toBeGreaterThan(0)
    }
  })

  it('interpolates placeholder parameters cleanly across locales', () => {
    setLocale('zh')
    expect(t('graph.statsOverview', { nodes: 12, totalNodes: 40, edges: 18, totalEdges: 60 })).toBe(
      '高频核心实体 · 展示 12/40 实体 · 18/60 关系',
    )

    setLocale('en')
    expect(t('graph.statsOverview', { nodes: 12, totalNodes: 40, edges: 18, totalEdges: 60 })).toBe(
      'Core Hubs · Showing 12/40 entities · 18/60 relations',
    )
  })

  it('persists locale changes and updates document lang and title', () => {
    setLocale('en')
    expect(locale.value).toBe('en')
    expect(document.documentElement.lang).toBe('en')
    expect(document.title).toBe(en['app.documentTitle'])
    expect(globalThis.localStorage.getItem('ira-locale')).toBe('en')

    expect(initLocale()).toBe('en')

    setLocale('zh')
    expect(locale.value).toBe('zh')
    expect(document.documentElement.lang).toBe('zh-CN')
    expect(document.title).toBe(zh['app.documentTitle'])
    expect(globalThis.localStorage.getItem('ira-locale')).toBe('zh')
  })

  it('translates graph entity types dynamically by current locale', () => {
    setLocale('zh')
    expect(translateGraphType('设备(推断)')).toBe('设备(推断)')
    expect(translateGraphType('未知')).toBe('未知')

    setLocale('en')
    expect(translateGraphType('设备(推断)')).toBe('Device (Inferred)')
    expect(translateGraphType('未知')).toBe('Unknown')
    expect(translateGraphType('CustomType')).toBe('CustomType')
  })
})
