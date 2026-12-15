<script setup lang="ts">
import { useI18n } from '../../i18n'
import type { EvaluationComparison, EvaluationGeneration, EvaluationResult } from '../../types/api'

defineProps<{
  current: EvaluationResult | null
  currentGeneration: EvaluationGeneration | null
  comparisonGeneration: EvaluationGeneration | null
  comparison: EvaluationComparison
}>()

const { t } = useI18n()
</script>

<template>
  <section class="comparison" aria-labelledby="comparison-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">{{ t('evalCompare.eyebrow') }}</span>
        <h2 id="comparison-title">{{ t('evalCompare.title') }}</h2>
      </div>
      <span class="compare-status" :class="comparison.status">
        {{ comparison.status === 'comparable' ? t('evalCompare.comparable') : t('evalCompare.notComparable') }}
      </span>
    </div>

    <template v-if="comparison.status === 'not_comparable'">
      <div v-if="currentGeneration || comparisonGeneration" class="compare-context">
        <span v-if="currentGeneration" class="compare-chip">
          {{ t('evalCompare.currentLabel') }}<code class="mono">{{ currentGeneration.generation }}</code>（{{ currentGeneration.status }}）
        </span>
        <span class="compare-chip">
          {{ t('evalCompare.compareLabel') }}<template v-if="comparisonGeneration"><code class="mono">{{ comparisonGeneration.generation }}</code>（{{ comparisonGeneration.status }}）</template><template v-else>{{ t('evalCompare.noCompareGen') }}</template>
        </span>
      </div>
      <p class="notice">{{ comparison.reason }}</p>
    </template>
    <div v-else class="compare-grid">
      <div class="generation-box">
        <span>{{ t('evalCompare.activeBox') }}</span>
        <strong class="mono">{{ currentGeneration?.generation }}</strong>
        <small>{{ current?.passed ? 'PASS' : current?.status }}</small>
      </div>
      <div class="delta-box">
        <span>{{ t('evalCompare.deltaBox') }}</span>
        <strong class="mono">{{ t('evalCompare.deltaCount', { count: Object.keys(comparison.metrics).length }) }}</strong>
        <small>{{ t('evalCompare.deltaHint') }}</small>
      </div>
      <div class="generation-box">
        <span>{{ t('evalCompare.compareBox') }}</span>
        <strong class="mono">{{ comparisonGeneration?.generation }}</strong>
        <small>{{ comparisonGeneration?.status }}</small>
      </div>
    </div>
  </section>
</template>

<style scoped>
/* 版本对比面板 */
.comparison {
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

/* 状态胶囊：小圆点 + 文字 */
.compare-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.compare-status::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-subtle);
}

.comparable::before {
  background: var(--color-success);
}

.not_comparable::before {
  background: var(--color-amber);
}

.compare-grid {
  display: grid;
  grid-template-columns: 1fr 0.7fr 1fr;
  gap: 8px;
  margin-top: 14px;
}

.generation-box,
.delta-box {
  padding: 12px 14px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  box-shadow: var(--color-inner-highlight);
}

.generation-box span,
.delta-box span {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 500;
}

strong {
  display: block;
  margin-top: 6px;
  color: var(--color-ink);
  font-size: 13px;
  font-weight: 500;
  overflow-wrap: anywhere;
}

.delta-box strong {
  font-size: 20px;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}

small {
  display: block;
  margin-top: 4px;
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
}

/* 不可对比说明：中性底 + 琥珀左侧细线 */
.notice {
  margin: 12px 0 0;
  padding: 10px 12px;
  border: 1px solid var(--color-line);
  border-left: 2px solid var(--color-amber);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface-subtle);
  font-size: 12.5px;
  line-height: 1.55;
}

.compare-context {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}

.compare-chip {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  padding: 4px 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-muted);
  font-size: 11.5px;
}

.compare-chip code {
  color: var(--color-ink);
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

@media (max-width: 720px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}
</style>
