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
      <span class="marker" aria-hidden="true">
        {{ stageState[stage] === 'done' ? '✓' : stageState[stage] === 'failed' ? '!' : stageState[stage] === 'current' ? '●' : '·' }}
      </span>
      <span class="stage-copy">
        <strong>{{ stage }}</strong>
        <small v-if="stage === 'Validation' && stageState[stage] === 'current'">{{ t('genTimeline.needValidation') }}</small>
        <small v-else-if="stage === 'Active' && stageState[stage] === 'current'">{{ t('genTimeline.onlineVersion') }}</small>
      </span>
    </li>
  </ol>
</template>

<style scoped>
.timeline {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin: 14px 0 0;
  padding: 0;
  list-style: none;
}

.timeline-step {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 12px;
}

.marker {
  display: grid;
  place-items: center;
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--color-surface);
  border: 1px solid var(--color-line-strong);
  font-size: 10.5px;
  font-weight: 700;
}

.timeline-step--done {
  border-color: var(--color-success-border);
  background: var(--color-success-soft);
  color: var(--color-success);
}

.timeline-step--done .marker {
  border-color: var(--color-success-border);
  background: var(--color-surface);
}

.timeline-step--current {
  border-color: var(--color-cobalt-border);
  background: var(--color-cobalt-soft);
  color: var(--color-cobalt);
  font-weight: 700;
}

.timeline-step--current .marker {
  border-color: var(--color-cobalt-border);
  background: var(--color-surface);
}

.timeline-step--failed {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.timeline-step--failed .marker {
  border-color: var(--color-danger-border);
  background: var(--color-surface);
}

.stage-copy {
  display: grid;
  min-width: 0;
}

.stage-copy strong {
  font-size: 12px;
}

.stage-copy small {
  color: inherit;
  opacity: 0.8;
  font-size: 10.5px;
  font-weight: 500;
}

@media (max-width: 650px) {
  .timeline {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
