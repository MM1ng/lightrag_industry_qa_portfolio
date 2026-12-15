<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from '../../i18n'
import type { GenerationSummary } from '../../types/api'

const props = defineProps<{ generation: GenerationSummary }>()
const { t } = useI18n()
const stages = ['Candidate', 'Validation', 'Promote', 'Active'] as const
const stageState = computed(() => {
  const status = props.generation.status.toLowerCase()
  if (status === 'active') return { Candidate: 'done', Validation: 'done', Promote: 'done', Active: 'current' }
  if (status === 'failed') return { Candidate: 'done', Validation: 'failed', Promote: 'pending', Active: 'pending' }
  if (status === 'ready') return { Candidate: 'done', Validation: 'current', Promote: 'pending', Active: 'pending' }
  if (status === 'archived') return { Candidate: 'done', Validation: 'done', Promote: 'done', Active: 'done' }
  return { Candidate: 'current', Validation: 'pending', Promote: 'pending', Active: 'pending' }
})
</script>

<template>
  <ol class="timeline" :aria-label="t('genTimeline.aria')">
    <li v-for="stage in stages" :key="stage" :class="`timeline-step timeline-step--${stageState[stage]}`">
      <!-- 细竖线上的小圆点，状态由颜色表达 -->
      <span class="marker" aria-hidden="true"></span>
      <span class="stage-copy">
        <strong>{{ stage }}</strong>
        <small v-if="stage === 'Validation' && stageState[stage] === 'current'">{{ t('genTimeline.needValidation') }}</small>
        <small v-else-if="stage === 'Active' && stageState[stage] === 'current'">{{ t('genTimeline.onlineVersion') }}</small>
      </span>
    </li>
  </ol>
</template>

<style scoped>
/* 活动时间线：细竖线 + 小圆点 */
.timeline {
  position: relative;
  display: grid;
  gap: 2px;
  margin: 12px 0 0;
  padding: 0;
  list-style: none;
}

.timeline-step {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 22px;
  padding: 1px 0 3px;
  color: var(--color-subtle);
  font-size: 12px;
}

/* 连接下一步的发丝竖线 */
.timeline-step:not(:last-child)::after {
  content: '';
  position: absolute;
  left: 4px;
  top: 14px;
  bottom: -5px;
  width: 1px;
  background: var(--color-line-strong);
}

.timeline-step--done:not(:last-child)::after {
  background: var(--color-success-border);
}

.marker {
  position: relative;
  z-index: 1;
  flex: none;
  width: 9px;
  height: 9px;
  margin-top: 4px;
  border: 1px solid var(--color-line-hover);
  border-radius: 50%;
  background: var(--color-surface);
}

.timeline-step--done {
  color: var(--color-ink-secondary);
}

.timeline-step--done .marker {
  border-color: var(--color-success);
  background: var(--color-success);
}

.timeline-step--current {
  color: var(--color-ink);
}

.timeline-step--current .marker {
  border-color: var(--color-brand);
  background: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-brand-soft);
}

.timeline-step--failed {
  color: var(--color-danger);
}

.timeline-step--failed .marker {
  border-color: var(--color-danger);
  background: var(--color-danger);
  box-shadow: 0 0 0 3px var(--color-danger-soft);
}

.stage-copy {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 8px;
  min-width: 0;
}

.stage-copy strong {
  font-size: 12px;
  font-weight: 500;
}

.stage-copy small {
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 400;
}

.timeline-step--failed .stage-copy small {
  color: inherit;
}
</style>
