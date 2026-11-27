<script setup lang="ts">
import type { EvaluationComparison, EvaluationGeneration, EvaluationResult } from '../../types/api'

defineProps<{
  current: EvaluationResult | null
  currentGeneration: EvaluationGeneration | null
  comparisonGeneration: EvaluationGeneration | null
  comparison: EvaluationComparison
}>()
</script>

<template>
  <section class="comparison" aria-labelledby="comparison-title">
    <div class="section-head">
      <div>
        <span class="eyebrow">GENERATION / DIFF</span>
        <h2 id="comparison-title">Generation 对比</h2>
      </div>
      <span class="compare-status" :class="comparison.status">
        {{ comparison.status === 'comparable' ? '可比较' : '不可比较' }}
      </span>
    </div>

    <template v-if="comparison.status === 'not_comparable'">
      <div v-if="currentGeneration || comparisonGeneration" class="compare-context">
        <span v-if="currentGeneration" class="compare-chip">
          当前评估：<code class="mono">{{ currentGeneration.generation }}</code>（{{ currentGeneration.status }}）
        </span>
        <span class="compare-chip">
          对比版本：<template v-if="comparisonGeneration"><code class="mono">{{ comparisonGeneration.generation }}</code>（{{ comparisonGeneration.status }}）</template><template v-else>暂无可对比历史版本</template>
        </span>
      </div>
      <p class="notice">{{ comparison.reason }}</p>
    </template>
    <div v-else class="compare-grid">
      <div class="generation-box">
        <span>当前 Active</span>
        <strong class="mono">{{ currentGeneration?.generation }}</strong>
        <small>{{ current?.passed ? 'PASS' : current?.status }}</small>
      </div>
      <div class="delta-box">
        <span>指标变化</span>
        <strong class="mono">{{ Object.keys(comparison.metrics).length }} 项</strong>
        <small>正值代表当前结果增加</small>
      </div>
      <div class="generation-box">
        <span>对比 Generation</span>
        <strong class="mono">{{ comparisonGeneration?.generation }}</strong>
        <small>{{ comparisonGeneration?.status }}</small>
      </div>
    </div>
  </section>
</template>

<style scoped>
.comparison {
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

.compare-status {
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
}

.comparable {
  border-color: var(--color-success-border);
  color: var(--color-success);
  background: var(--color-success-soft);
}

.not_comparable {
  border-color: var(--color-amber-border);
  color: var(--color-amber);
  background: var(--color-amber-soft);
}

.compare-grid {
  display: grid;
  grid-template-columns: 1fr 0.7fr 1fr;
  gap: 12px;
  margin-top: 16px;
}

.generation-box,
.delta-box {
  padding: 14px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.generation-box span,
.delta-box span {
  display: block;
  color: var(--color-muted);
  font-size: 11.5px;
}

strong {
  display: block;
  margin-top: 8px;
  color: var(--color-ink);
  font-size: 14.5px;
  overflow-wrap: anywhere;
}

small {
  display: block;
  margin-top: 6px;
  color: var(--color-muted);
  font-size: 12px;
}

.notice {
  margin: 12px 0 0;
  padding: 12px 14px;
  border: 1px solid var(--color-amber-border);
  border-radius: var(--radius-control);
  color: var(--color-amber);
  background: var(--color-amber-soft);
  font-size: 13px;
  line-height: 1.55;
}

.compare-context {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 14px;
}

.compare-chip {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  padding: 6px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 12px;
}

.compare-chip code {
  color: var(--color-ink);
  font-size: 12px;
  overflow-wrap: anywhere;
}

@media (max-width: 720px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}
</style>
