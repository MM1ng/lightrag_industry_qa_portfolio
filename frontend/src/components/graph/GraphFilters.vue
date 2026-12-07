<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'

const { t, isEnglish } = useI18n()

export type GraphViewMode = '2d' | '3d' | 'table' | 'native'

const props = withDefaults(
  defineProps<{
    activeQuery?: string
    activeHops?: 1 | 2
  }>(),
  {
    activeQuery: '',
    activeHops: 1,
  },
)

const showNodeLabels = defineModel<boolean>('showNodeLabels', { required: true })
const showEdgeLabels = defineModel<boolean>('showEdgeLabels', { required: true })
const viewMode = defineModel<GraphViewMode>('viewMode', { default: '2d' })
const limit = defineModel<number>('limit', { default: 80 })
const emit = defineEmits<{ overview: []; search: [query: string, hops: 1 | 2] }>()

const session = useSessionStore()
const query = shallowRef(props.activeQuery)
const hops = shallowRef<1 | 2>(props.activeHops)

watch(
  () => props.activeQuery,
  (val) => {
    query.value = val
  },
)

watch(
  () => props.activeHops,
  (val) => {
    hops.value = val
  },
)

const shortcuts = computed(() => {
  const matched = session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)
  const name = matched?.name ?? ''
  if (/(超聚变|xfusion|fusion|服务器|算力|白皮书|g8600|2288)/i.test(name)) {
    return isEnglish.value
      ? ['FusionServer', 'GPU', 'Liquid Cooling', 'iBMC']
      : ['FusionServer', 'GPU', '液冷', 'iBMC']
  }
  return isEnglish.value
    ? ['Centrifugal Pump', 'Bearing', 'Mechanical Seal', 'Vibration']
    : ['离心泵', '轴承', '机械密封', '振动']
})

const viewModes = computed<Array<{ id: GraphViewMode; label: string }>>(() => [
  { id: '2d', label: t('graph.mode2d') },
  { id: '3d', label: t('graph.mode3d') },
  { id: 'table', label: t('graph.modeTable') },
  { id: 'native', label: t('graph.modeNative') },
])

function overview() {
  query.value = ''
  hops.value = 1
  emit('overview')
}

function search(value = query.value) {
  const clean = value.trim()
  if (!clean) return overview()
  query.value = clean
  emit('search', clean, hops.value)
}
</script>

<template>
  <div class="graph-tools">
    <form class="search-tools" role="search" :aria-label="t('graph.searchAria')" @submit.prevent="search()">
      <div class="search-field">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
          <circle cx="10.5" cy="10.5" r="5.5" />
          <path d="m15 15 4 4" />
        </svg>
        <input v-model="query" type="search" :aria-label="t('graph.searchInputAria')" :placeholder="t('graph.searchPlaceholder')" maxlength="200" />
      </div>
      <button class="search-action" type="submit">{{ t('graph.searchBtn') }}</button>
    </form>

    <div class="view-tools">
      <div class="mode-switch" role="group" :aria-label="t('graph.modeSwitchAria')">
        <button
          v-for="item in viewModes"
          :key="item.id"
          type="button"
          class="mode-btn"
          :class="{ active: viewMode === item.id }"
          :aria-pressed="viewMode === item.id"
          @click="viewMode = item.id"
        >
          {{ item.label }}
        </button>
      </div>

      <label class="hop-field">
        <span>{{ t('graph.hopsLabel') }}</span>
        <select v-model="hops">
          <option :value="1">{{ t('graph.hop1') }}</option>
          <option :value="2">{{ t('graph.hop2') }}</option>
        </select>
      </label>

      <label v-if="!props.activeQuery" class="hop-field">
        <span>{{ t('graph.limitLabel') }}</span>
        <select v-model.number="limit">
          <option :value="50">50</option>
          <option :value="80">80</option>
          <option :value="150">150</option>
          <option :value="300">300</option>
          <option :value="500">500</option>
          <option :value="0">{{ t('graph.limitAll') }}</option>
        </select>
      </label>

      <button class="overview-action" type="button" @click="overview">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
          <path d="M9 4H4v5m11-5h5v5m0 6v5h-5M4 15v5h5" />
          <circle cx="12" cy="12" r="3" />
        </svg>
        {{ t('graph.overviewBtn') }}
      </button>

      <details v-if="viewMode !== 'table'" class="display-settings">
        <summary>{{ t('graph.displaySettings') }}</summary>
        <div class="label-options">
          <label><input v-model="showNodeLabels" type="checkbox" /> {{ t('graph.showNodeLabels') }}</label>
          <label><input v-model="showEdgeLabels" type="checkbox" /> {{ t('graph.showEdgeLabels') }}</label>
        </div>
      </details>
    </div>

    <div class="shortcuts">
      <span>{{ t('graph.shortcutsLabel') }}</span>
      <button v-for="shortcut in shortcuts" :key="shortcut" type="button" @click="search(shortcut)">
        {{ shortcut }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.graph-tools {
  container: graph-tools / inline-size;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 12px;
  padding: 14px clamp(16px, 2.2vw, 22px);
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

.search-tools {
  display: grid;
  flex: 1 1 280px;
  min-inline-size: 0;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 8px;
}

.search-field {
  display: flex;
  min-inline-size: 0;
  min-block-size: 38px;
  align-items: center;
  gap: 8px;
  padding-inline: 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.search-field svg,
.overview-action svg {
  flex: none;
  inline-size: 16px;
  block-size: 16px;
}

.search-field svg {
  color: var(--color-muted);
}

.search-field:focus-within {
  border-color: var(--color-brand);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.search-field input {
  inline-size: 100%;
  min-inline-size: 0;
  min-block-size: 36px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-ink);
  font-size: 13.5px;
}

.search-field input:focus {
  outline: none;
}

.search-field input::placeholder {
  color: var(--color-muted);
}

.view-tools {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.mode-switch {
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
}

.mode-btn {
  min-block-size: 30px;
  padding: 0 11px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.mode-btn.active {
  background: var(--color-brand-gradient);
  color: #ffffff;
}

.hop-field {
  display: flex;
  gap: 6px;
  align-items: center;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 600;
}

.hop-field select {
  min-block-size: 38px;
  padding-inline: 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 13px;
  font-weight: 600;
}

.search-action,
.overview-action,
.display-settings summary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-block-size: 38px;
  padding-inline: 14px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, filter 0.15s ease;
}

.search-action {
  border: 0;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
  color: #ffffff;
}

.search-action:hover {
  filter: brightness(1.06);
}

.overview-action {
  background: var(--color-surface);
  color: var(--color-ink-secondary);
}

.overview-action:hover,
.display-settings summary:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.display-settings {
  position: relative;
}

.display-settings summary {
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  list-style: none;
}

.label-options {
  position: absolute;
  z-index: 5;
  inset-block-start: calc(100% + 6px);
  inset-inline-end: 0;
  inline-size: max-content;
  display: grid;
  gap: 7px;
  padding: 11px 13px;
  border: 1px solid var(--color-line-strong);
  border-radius: 12px;
  background: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.label-options label {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  color: var(--color-ink-secondary);
  cursor: pointer;
}

.label-options input {
  margin: 0;
  accent-color: var(--color-brand);
}

.shortcuts {
  display: flex;
  flex: 0 0 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  color: var(--color-muted);
  font-size: 12px;
}

.shortcuts button {
  min-block-size: 27px;
  padding: 2px 11px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.shortcuts button:hover {
  background: var(--color-brand-soft-hover);
}

@container graph-tools (inline-size < 460px) {
  .view-tools {
    flex: 0 0 100%;
  }

  .hop-field span {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }

  .label-options {
    inset-inline-end: auto;
    inset-inline-start: 0;
  }
}
</style>
