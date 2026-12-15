<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from '../../i18n'
import type { EvaluationResult } from '../../types/api'

const props = defineProps<{ result: EvaluationResult | null }>()
const { t, isEnglish } = useI18n()
const cards = computed(() => [
  { key: 'positive_match_count', label: t('evalSummary.cardPos'), format: (v: unknown) => `${v ?? 0}/${props.result?.metrics.positive_question_count ?? 0}` },
  { key: 'negative_passed_count', label: t('evalSummary.cardNeg'), format: (v: unknown) => `${v ?? 0}/${props.result?.metrics.negative_question_count ?? 0}` },
  { key: 'citation_gate', label: t('evalSummary.cardCitation'), format: (v: unknown) => (v === null || v === undefined ? '—' : (v ? 'PASS' : 'FAIL')) },
  { key: 'trace_gate', label: t('evalSummary.cardTrace'), format: (v: unknown) => (v === null || v === undefined ? '—' : (v ? 'PASS' : 'FAIL')) },
  { key: 'latency_ms', label: t('evalSummary.cardLatency'), format: (v: unknown) => `${v ?? 0} ms` },
])

// KPI 卡片辅助：由指标值推导色调与细进度条比例（仅影响视觉）
const ratioTotals: Record<string, 'positive_question_count' | 'negative_question_count'> = {
  positive_match_count: 'positive_question_count',
  negative_passed_count: 'negative_question_count',
}

function metricRatio(key: string): number | null {
  const totalKey = ratioTotals[key]
  if (!totalKey || !props.result) return null
  const total = Number(props.result.metrics[totalKey] ?? 0)
  if (!total) return null
  const value = Number(props.result.metrics[key] ?? 0)
  return Math.max(0, Math.min(1, value / total))
}

function metricTone(key: string): 'pass' | 'fail' | 'neutral' {
  if (key !== 'citation_gate' && key !== 'trace_gate') return 'neutral'
  const value = props.result?.metrics[key]
  if (value === null || value === undefined) return 'neutral'
  return value ? 'pass' : 'fail'
}
</script>

<template>
  <section class="summary" aria-labelledby="summary-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('evalSummary.eyebrow') }}</span>
        <h2 id="summary-title">{{ t('evalSummary.title') }}</h2>
      </div>
      <span
        v-if="result"
        class="status"
        :class="[result.passed ? 'status--pass' : 'status--fail', { 'status--warn': !result.passed && result.status !== 'failed' }]"
      >
        {{ result.passed ? 'PASS' : result.status === 'failed' ? 'FAIL' : 'AVAILABLE' }}
      </span>
    </div>

    <div v-if="result" class="metric-grid">
      <article v-for="card in cards" :key="card.key" class="metric" :data-tone="metricTone(card.key)">
        <span class="metric-label">{{ card.label }}</span>
        <strong class="mono">{{ card.format(result.metrics[card.key]) }}</strong>
        <span v-if="metricRatio(card.key) !== null" class="metric-bar" aria-hidden="true">
          <i :style="{ width: `${(metricRatio(card.key) ?? 0) * 100}%` }"></i>
        </span>
      </article>
    </div>

    <p v-if="result" class="source mono">
      {{ result.source?.artifact_name }} · {{ result.finished_at ? new Date(result.finished_at).toLocaleString(isEnglish ? 'en-US' : 'zh-CN') : t('evalSummary.timeUnknown') }}
    </p>
    <div v-else class="empty-box">{{ t('evalSummary.empty') }}</div>
  </section>
</template>

<style scoped>
/* 离线评测 KPI 指标条 */
.summary {
  padding: 16px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: center;
}

.eyebrow {
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

h2 {
  margin: 3px 0 0;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

/* PASS / WARN / FAIL：小圆点胶囊 */
.status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
}

.status::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.status--pass::before {
  background: var(--color-success);
}

.status--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
}

.status--fail::before {
  background: var(--color-danger);
}

.status--warn {
  border-color: var(--color-line-strong);
  color: var(--color-ink-secondary);
}

.status--warn::before {
  background: var(--color-amber);
}

/* 一排细边框指标卡 */
.metric-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  margin-top: 14px;
}

.metric {
  display: flex;
  flex-direction: column;
  min-height: 78px;
  padding: 12px 14px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  box-shadow: var(--color-inner-highlight);
}

.metric-label {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 500;
}

.metric strong {
  display: block;
  margin-top: 8px;
  color: var(--color-ink);
  font-size: 22px;
  font-weight: 500;
  letter-spacing: -0.03em;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.metric[data-tone='pass'] strong {
  color: var(--color-success);
}

.metric[data-tone='fail'] strong {
  color: var(--color-danger);
}

/* 细进度条 */
.metric-bar {
  display: block;
  height: 2px;
  margin-top: auto;
  padding-top: 0;
  border-radius: 2px;
  background: var(--color-line-strong);
  overflow: hidden;
  transform: translateY(4px);
}

.metric-bar i {
  display: block;
  height: 100%;
  border-radius: 2px;
  background: var(--color-ink-secondary);
}

.source {
  margin: 12px 0 0;
  color: var(--color-subtle);
  font-size: 11px;
}

.empty-box {
  margin-top: 14px;
  padding: 16px;
  border: 1px dashed var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  font-size: 13px;
}

@media (max-width: 860px) {
  .metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
