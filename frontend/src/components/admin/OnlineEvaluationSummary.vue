<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useI18n } from '../../i18n'
import ConfirmDialog from '../ConfirmDialog.vue'
import type { OnlineEvaluationSummary, OnlineRateMetric } from '../../types/api'

const { t } = useI18n()

const props = defineProps<{
  summary: OnlineEvaluationSummary | null
  loading: boolean
  batchEvaluating: boolean
}>()

const emit = defineEmits<{ evaluateBatch: [limit: number] }>()

const confirmOpen = shallowRef(false)
const batchSize = 5

const canRunBatch = computed(() =>
  Boolean(props.summary?.judge_configured)
  && !props.batchEvaluating
  && !props.loading
  && (props.summary?.total_queries ?? 0) > 0,
)

const sampleModeText = computed(() => {
  const rate = props.summary?.sample_rate ?? 0
  return rate > 0
    ? t('onlineSummary.sampleAuto', { rate: (rate * 100).toFixed(0) })
    : t('onlineSummary.sampleManual')
})

function formatRate(metric?: OnlineRateMetric | null): string {
  if (!metric || metric.value === null || metric.value === undefined) return '—'
  return `${(metric.value * 100).toFixed(1)}%`
}

function formatScore(value?: number | null): string {
  if (value === null || value === undefined) return '—'
  return value.toFixed(2)
}

function formatLatency(value?: number | null): string {
  if (value === null || value === undefined) return '—'
  return `${Math.round(value)} ms`
}

function confirmRunBatch() {
  confirmOpen.value = false
  emit('evaluateBatch', batchSize)
}
</script>

<template>
  <section class="online-summary" aria-labelledby="online-summary-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('onlineSummary.eyebrow') }}</span>
        <h2 id="online-summary-title">{{ t('onlineSummary.title') }}</h2>
        <div v-if="summary" class="meta-pills">
          <span class="meta-pill">{{ sampleModeText }}</span>
          <span class="meta-pill mono">{{ t('onlineSummary.judgeModel', { model: summary.judge_model }) }}</span>
          <span v-if="!summary.judge_configured" class="meta-pill meta-pill--warn">
            {{ t('onlineSummary.noJudgeKey') }}
          </span>
        </div>
      </div>

      <button
        type="button"
        class="batch-btn"
        :disabled="!canRunBatch"
        @click="confirmOpen = true"
      >
        {{ batchEvaluating ? t('onlineSummary.batchRunning') : t('onlineSummary.batchBtn', { size: batchSize }) }}
      </button>
    </div>

    <div v-if="summary" class="groups">
      <div class="metric-grid" :aria-label="t('onlineSummary.gridAria')">
        <article class="metric">
          <span>{{ t('onlineSummary.recentDays', { days: summary.window_days }) }}</span>
          <strong class="mono">{{ summary.total_queries }}</strong>
          <small>{{ t('onlineSummary.answeredRefused', { answered: summary.answered_count, refused: summary.insufficient_evidence_count + summary.refused_count }) }}</small>
        </article>
        <article class="metric">
          <span>{{ t('onlineSummary.citationRate') }}</span>
          <strong class="mono">{{ formatRate(summary.citation_presence_rate) }}</strong>
          <small>{{ t('onlineSummary.citationRateSub', { num: summary.citation_presence_rate.numerator, den: summary.citation_presence_rate.denominator }) }}</small>
        </article>
        <article class="metric">
          <span>{{ t('onlineSummary.negFeedbackRate') }}</span>
          <strong class="mono">{{ formatRate(summary.negative_feedback_rate) }}</strong>
          <small>{{ t('onlineSummary.negFeedbackSub', { unhelpful: summary.unhelpful_count, total: summary.feedback_count }) }}</small>
        </article>
        <article class="metric">
          <span>{{ t('onlineSummary.p50') }}</span>
          <strong class="mono">{{ formatLatency(summary.latency_p50_ms) }}</strong>
          <small>{{ t('onlineSummary.avgLatency', { val: formatLatency(summary.latency_avg_ms) }) }}</small>
        </article>
        <article class="metric">
          <span>{{ t('onlineSummary.p95') }}</span>
          <strong class="mono">{{ formatLatency(summary.latency_p95_ms) }}</strong>
          <small>{{ t('onlineSummary.latencySamples', { count: summary.latency_sample_count }) }}</small>
        </article>
      </div>

      <div class="score-grid" :aria-label="t('onlineSummary.aiGridAria')">
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.aiEvaluated') }}</span>
          <strong class="mono">{{ summary.ai_evaluated_count }}</strong>
          <small>
            PASS {{ summary.ai_pass_count }} · WARN {{ summary.ai_warn_count }} · FAIL {{ summary.ai_fail_count }}
          </small>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.faithfulness') }}</span>
          <strong class="mono">{{ formatScore(summary.avg_faithfulness) }}</strong>
          <small>{{ t('onlineSummary.faithfulnessSub') }}</small>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.relevance') }}</span>
          <strong class="mono">{{ formatScore(summary.avg_answer_relevance) }}</strong>
          <small>{{ t('onlineSummary.relevanceSub') }}</small>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.citOverall') }}</span>
          <strong class="mono">
            {{ formatScore(summary.avg_citation_support) }} / {{ formatScore(summary.avg_overall_score) }}
          </strong>
          <small>{{ t('onlineSummary.citOverallSub') }}</small>
        </article>
      </div>
    </div>

    <div v-else class="empty-box">{{ t('onlineSummary.empty') }}</div>

    <ConfirmDialog
      :open="confirmOpen"
      :title="t('onlineSummary.confirmTitle')"
      :description="t('onlineSummary.confirmDesc', { model: summary?.judge_model ?? t('onlineSummary.configuredModel'), size: batchSize })"
      :confirm-label="t('onlineSummary.confirmLabel')"
      @confirm="confirmRunBatch"
      @cancel="confirmOpen = false"
    />
  </section>
</template>

<style scoped>
.online-summary {
  padding: 20px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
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

.meta-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}

.meta-pill {
  padding: 3px 10px;
  border: 1px solid var(--color-line);
  border-radius: 999px;
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11.5px;
}

.meta-pill--warn {
  border-color: var(--color-amber-border);
  color: var(--color-amber);
  background: var(--color-amber-soft);
}

.batch-btn {
  min-height: 38px;
  padding: 0 16px;
  border: 0;
  border-radius: var(--radius-control);
  background: var(--color-brand-gradient);
  color: #ffffff;
  font-size: 13px;
  font-weight: 600;
  box-shadow: var(--color-brand-glow);
  transition: filter 0.15s ease, opacity 0.15s ease;
}

.batch-btn:hover:not(:disabled) {
  filter: brightness(1.06);
}

.batch-btn:disabled {
  opacity: 0.45;
  box-shadow: none;
  cursor: not-allowed;
}

.groups {
  display: grid;
  gap: 12px;
  margin-top: 18px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
}

.score-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.metric {
  min-height: 92px;
  padding: 14px 16px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.metric--ai {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
}

.metric span {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
}

.metric strong {
  display: block;
  margin-top: 8px;
  color: var(--color-ink);
  font-size: 19px;
}

.metric small {
  display: block;
  margin-top: 6px;
  color: var(--color-muted);
  font-size: 11px;
}

.empty-box {
  margin-top: 16px;
  padding: 18px;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface-subtle);
  font-size: 13.5px;
}

@media (max-width: 960px) {
  .metric-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .score-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 600px) {
  .metric-grid,
  .score-grid {
    grid-template-columns: 1fr;
  }
}
</style>
