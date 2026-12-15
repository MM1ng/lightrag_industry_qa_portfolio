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

// 细进度条宽度（0~1 的比例/评分），空值返回 null 不渲染
function barWidth(value?: number | null): string | null {
  if (value === null || value === undefined || Number.isNaN(value)) return null
  return `${Math.max(0, Math.min(1, value)) * 100}%`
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
          <i v-if="barWidth(summary.citation_presence_rate?.value)" class="metric-bar" aria-hidden="true"><b :style="{ width: barWidth(summary.citation_presence_rate?.value) ?? '0%' }"></b></i>
        </article>
        <article class="metric">
          <span>{{ t('onlineSummary.negFeedbackRate') }}</span>
          <strong class="mono">{{ formatRate(summary.negative_feedback_rate) }}</strong>
          <small>{{ t('onlineSummary.negFeedbackSub', { unhelpful: summary.unhelpful_count, total: summary.feedback_count }) }}</small>
          <i v-if="barWidth(summary.negative_feedback_rate?.value)" class="metric-bar metric-bar--danger" aria-hidden="true"><b :style="{ width: barWidth(summary.negative_feedback_rate?.value) ?? '0%' }"></b></i>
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
          <small class="verdicts">
            <span class="verdict verdict--pass">PASS <em class="mono">{{ summary.ai_pass_count }}</em></span>
            <span class="verdict verdict--warn">WARN <em class="mono">{{ summary.ai_warn_count }}</em></span>
            <span class="verdict verdict--fail">FAIL <em class="mono">{{ summary.ai_fail_count }}</em></span>
          </small>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.faithfulness') }}</span>
          <strong class="mono">{{ formatScore(summary.avg_faithfulness) }}</strong>
          <small>{{ t('onlineSummary.faithfulnessSub') }}</small>
          <i v-if="barWidth(summary.avg_faithfulness)" class="metric-bar" aria-hidden="true"><b :style="{ width: barWidth(summary.avg_faithfulness) ?? '0%' }"></b></i>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.relevance') }}</span>
          <strong class="mono">{{ formatScore(summary.avg_answer_relevance) }}</strong>
          <small>{{ t('onlineSummary.relevanceSub') }}</small>
          <i v-if="barWidth(summary.avg_answer_relevance)" class="metric-bar" aria-hidden="true"><b :style="{ width: barWidth(summary.avg_answer_relevance) ?? '0%' }"></b></i>
        </article>
        <article class="metric metric--ai">
          <span>{{ t('onlineSummary.citOverall') }}</span>
          <strong class="mono">
            {{ formatScore(summary.avg_citation_support) }} / {{ formatScore(summary.avg_overall_score) }}
          </strong>
          <small>{{ t('onlineSummary.citOverallSub') }}</small>
          <i v-if="barWidth(summary.avg_overall_score)" class="metric-bar" aria-hidden="true"><b :style="{ width: barWidth(summary.avg_overall_score) ?? '0%' }"></b></i>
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
/* 在线评测 KPI 指标条 */
.online-summary {
  padding: 16px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
}

.section-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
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

.meta-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.meta-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 20px;
  padding: 0 8px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-muted);
  font-size: 11px;
}

.meta-pill--warn {
  color: var(--color-ink-secondary);
}

.meta-pill--warn::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-amber);
}

/* 高对比反色主按钮 */
.batch-btn {
  min-height: 30px;
  padding: 0 14px;
  border: 0;
  border-radius: var(--radius-control);
  background: var(--color-cta-bg);
  color: var(--color-cta-ink);
  font-size: 12.5px;
  font-weight: 500;
  box-shadow: var(--color-cta-shadow);
  transition: background-color 0.14s ease, opacity 0.14s ease;
}

.batch-btn:hover:not(:disabled) {
  background: var(--color-cta-hover);
}

.batch-btn:disabled {
  opacity: 0.4;
  box-shadow: none;
  cursor: not-allowed;
}

.groups {
  display: grid;
  gap: 8px;
  margin-top: 14px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.score-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

/* 细边框指标卡：大号等宽数字 + 小号灰色标签 */
.metric {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 86px;
  padding: 12px 14px 14px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  box-shadow: var(--color-inner-highlight);
  overflow: hidden;
}

/* AI 评分组：左上角品牌小标记代替整块彩色底 */
.metric--ai::after {
  content: 'AI';
  position: absolute;
  top: 10px;
  right: 10px;
  padding: 0 5px;
  border: 1px solid var(--color-brand-border);
  border-radius: 4px;
  color: var(--color-brand);
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 500;
  line-height: 15px;
  letter-spacing: 0.04em;
}

.metric > span {
  display: block;
  padding-right: 22px;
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

.metric small {
  display: block;
  margin-top: 5px;
  color: var(--color-subtle);
  font-size: 11px;
}

/* 细进度条 */
.metric-bar {
  display: block;
  height: 2px;
  margin-top: auto;
  border-radius: 2px;
  background: var(--color-line-strong);
  overflow: hidden;
  transform: translateY(6px);
}

.metric-bar b {
  display: block;
  height: 100%;
  border-radius: 2px;
  background: var(--color-ink-secondary);
}

.metric-bar--danger b {
  background: var(--color-danger);
}

/* PASS / WARN / FAIL 小圆点计数 */
.verdicts {
  display: flex !important;
  flex-wrap: wrap;
  gap: 4px 10px;
}

.verdict {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 10.5px;
  letter-spacing: 0.02em;
}

.verdict::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.verdict em {
  color: var(--color-ink-secondary);
  font-style: normal;
}

.verdict--pass::before {
  background: var(--color-success);
}

.verdict--warn::before {
  background: var(--color-amber);
}

.verdict--fail::before {
  background: var(--color-danger);
}

.empty-box {
  margin-top: 14px;
  padding: 16px;
  border: 1px dashed var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  font-size: 13px;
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
