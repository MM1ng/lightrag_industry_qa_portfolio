<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import ConfirmDialog from '../ConfirmDialog.vue'
import type { OnlineEvaluationSummary, OnlineRateMetric } from '../../types/api'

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
    ? `异步自动采样 ${(rate * 100).toFixed(0)}%`
    : '按需手动触发 · 自动采样 0%'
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
        <span class="eyebrow">ONLINE / REAL CHAT TELEMETRY</span>
        <h2 id="online-summary-title">在线对话评测总览</h2>
        <div v-if="summary" class="meta-pills">
          <span class="meta-pill">{{ sampleModeText }}</span>
          <span class="meta-pill mono">裁判模型 · {{ summary.judge_model }}</span>
          <span v-if="!summary.judge_configured" class="meta-pill meta-pill--warn">
            未配置裁判 API 密钥
          </span>
        </div>
      </div>

      <button
        type="button"
        class="batch-btn"
        :disabled="!canRunBatch"
        @click="confirmOpen = true"
      >
        {{ batchEvaluating ? 'AI 评测执行中…' : `批量 AI 评测（最多 ${batchSize} 条）` }}
      </button>
    </div>

    <div v-if="summary" class="groups">
      <div class="metric-grid" aria-label="线上运行与用户反馈指标">
        <article class="metric">
          <span>近 {{ summary.window_days }} 天对话</span>
          <strong class="mono">{{ summary.total_queries }}</strong>
          <small>回答 {{ summary.answered_count }} · 拒答 {{ summary.insufficient_evidence_count + summary.refused_count }}</small>
        </article>
        <article class="metric">
          <span>回答引用覆盖率</span>
          <strong class="mono">{{ formatRate(summary.citation_presence_rate) }}</strong>
          <small>{{ summary.citation_presence_rate.numerator }}/{{ summary.citation_presence_rate.denominator }} 条含引用</small>
        </article>
        <article class="metric">
          <span>用户负反馈率</span>
          <strong class="mono">{{ formatRate(summary.negative_feedback_rate) }}</strong>
          <small>点踩 {{ summary.unhelpful_count }} / 反馈 {{ summary.feedback_count }}</small>
        </article>
        <article class="metric">
          <span>P50 端到端延迟</span>
          <strong class="mono">{{ formatLatency(summary.latency_p50_ms) }}</strong>
          <small>均值 {{ formatLatency(summary.latency_avg_ms) }}</small>
        </article>
        <article class="metric">
          <span>P95 端到端延迟</span>
          <strong class="mono">{{ formatLatency(summary.latency_p95_ms) }}</strong>
          <small>{{ summary.latency_sample_count }} 条记录耗时</small>
        </article>
      </div>

      <div class="score-grid" aria-label="在线 AI 裁判质量分">
        <article class="metric metric--ai">
          <span>AI 已评测样本</span>
          <strong class="mono">{{ summary.ai_evaluated_count }}</strong>
          <small>
            PASS {{ summary.ai_pass_count }} · WARN {{ summary.ai_warn_count }} · FAIL {{ summary.ai_fail_count }}
          </small>
        </article>
        <article class="metric metric--ai">
          <span>忠实度 Faithfulness</span>
          <strong class="mono">{{ formatScore(summary.avg_faithfulness) }}</strong>
          <small>回答是否严格依据检索片段</small>
        </article>
        <article class="metric metric--ai">
          <span>相关性 AnswerRelevance</span>
          <strong class="mono">{{ formatScore(summary.avg_answer_relevance) }}</strong>
          <small>是否直击问题或合理拒答</small>
        </article>
        <article class="metric metric--ai">
          <span>引用支撑 / 综合均分</span>
          <strong class="mono">
            {{ formatScore(summary.avg_citation_support) }} / {{ formatScore(summary.avg_overall_score) }}
          </strong>
          <small>引用页码与结论一致度</small>
        </article>
      </div>
    </div>

    <div v-else class="empty-box">暂无在线对话记录。</div>

    <ConfirmDialog
      :open="confirmOpen"
      title="批量运行在线 AI 评测"
      :description="`将使用 ${summary?.judge_model ?? '已配置模型'} 对当前筛选下最多 ${batchSize} 条尚未评分的真实对话调用 LLM 裁判打分，是否确认执行？`"
      confirm-label="确认评测"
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
