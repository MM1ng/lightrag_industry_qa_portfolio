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
</script>

<template>
  <section class="summary" aria-labelledby="summary-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('evalSummary.eyebrow') }}</span>
        <h2 id="summary-title">{{ t('evalSummary.title') }}</h2>
      </div>
      <span v-if="result" class="status" :class="result.passed ? 'status--pass' : 'status--fail'">
        {{ result.passed ? 'PASS' : result.status === 'failed' ? 'FAIL' : 'AVAILABLE' }}
      </span>
    </div>

    <div v-if="result" class="metric-grid">
      <article v-for="card in cards" :key="card.key" class="metric">
        <span>{{ card.label }}</span>
        <strong class="mono">{{ card.format(result.metrics[card.key]) }}</strong>
      </article>
    </div>

    <p v-if="result" class="source mono">
      {{ result.source?.artifact_name }} · {{ result.finished_at ? new Date(result.finished_at).toLocaleString(isEnglish ? 'en-US' : 'zh-CN') : t('evalSummary.timeUnknown') }}
    </p>
    <div v-else class="empty-box">{{ t('evalSummary.empty') }}</div>
  </section>
</template>

<style scoped>
.summary {
  padding: 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: flex-start;
}

.eyebrow {
  color: var(--color-cobalt);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

h2 {
  margin: 4px 0 0;
  font-size: 18px;
  color: var(--color-ink);
}

.status {
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
}

.status--pass {
  border-color: var(--color-success-border);
  color: var(--color-success);
  background: var(--color-success-soft);
}

.status--fail {
  border-color: var(--color-danger-border);
  color: var(--color-danger);
  background: var(--color-danger-soft);
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-top: 18px;
}

.metric {
  min-height: 86px;
  padding: 14px 16px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.metric span {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
}

.metric strong {
  display: block;
  margin-top: 10px;
  color: var(--color-ink);
  font-size: 20px;
}

.source {
  margin: 14px 0 0;
  color: var(--color-muted);
  font-size: 11.5px;
}

.empty-box {
  margin-top: 16px;
  padding: 18px;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface-subtle);
  font-size: 13.5px;
}

@media (max-width: 860px) {
  .metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
