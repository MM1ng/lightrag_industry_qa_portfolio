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
/* 悬浮薄磨砂工具条：搜索 / 视图切换 / 跳数 / 概览 / 显示设置 */
.graph-tools {
  container: graph-tools / inline-size;
  position: sticky;
  inset-block-start: 8px;
  z-index: 4;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  margin: 8px 8px 0;
  padding: 6px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface-glass);
  backdrop-filter: blur(14px) saturate(1.25);
  box-shadow: var(--color-inner-highlight), var(--shadow-floating);
}

.search-tools {
  display: grid;
  flex: 1 1 260px;
  min-inline-size: 0;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 6px;
}

.search-field {
  display: flex;
  min-inline-size: 0;
  min-block-size: 30px;
  align-items: center;
  gap: 7px;
  padding-inline: 9px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  transition: border-color 0.12s ease, box-shadow 0.12s ease, background-color 0.12s ease;
}

.search-field:hover {
  border-color: var(--color-line-strong);
}

.search-field svg,
.overview-action svg {
  flex: none;
  inline-size: 14px;
  block-size: 14px;
}

.search-field svg {
  color: var(--color-subtle);
}

.search-field:focus-within {
  border-color: var(--color-brand-border);
  background: var(--color-surface);
  box-shadow: 0 0 0 2px var(--color-focus);
}

.search-field input {
  inline-size: 100%;
  min-inline-size: 0;
  min-block-size: 28px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-ink);
  font-size: 13px;
}

.search-field input:focus {
  outline: none;
}

.search-field input::placeholder {
  color: var(--color-subtle);
}

.view-tools {
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
}

/* Linear 式 segmented control：外框 + 选中项微亮底色 */
.mode-switch {
  display: inline-flex;
  gap: 1px;
  padding: 2px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.mode-btn {
  min-block-size: 24px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.mode-btn:hover {
  color: var(--color-ink-secondary);
}

.mode-btn.active {
  border-color: var(--color-line-strong);
  background: var(--color-surface-muted);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
}

.mode-btn:focus-visible,
.search-action:focus-visible,
.overview-action:focus-visible,
.display-settings summary:focus-visible,
.hop-field select:focus-visible,
.shortcuts button:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--color-focus);
}

.hop-field {
  display: flex;
  gap: 5px;
  align-items: center;
  color: var(--color-subtle);
  font-size: 12px;
  font-weight: 500;
}

.hop-field select {
  min-block-size: 30px;
  padding-inline: 8px 4px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.hop-field select:hover {
  border-color: var(--color-line-strong);
}

.search-action,
.overview-action,
.display-settings summary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-block-size: 30px;
  padding-inline: 11px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 12.5px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

/* 主按钮：高对比反色 */
.search-action {
  border-color: transparent;
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  color: var(--color-cta-ink);
}

.search-action:hover {
  background: var(--color-cta-hover);
}

/* 次级按钮：发丝线 + 微高光 */
.overview-action,
.display-settings summary {
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
}

.overview-action:hover,
.display-settings summary:hover,
.display-settings[open] summary {
  border-color: var(--color-line-hover);
  background: var(--color-surface-muted);
  color: var(--color-ink);
}

.display-settings {
  position: relative;
}

.display-settings summary {
  list-style: none;
}

.display-settings summary::-webkit-details-marker {
  display: none;
}

.label-options {
  position: absolute;
  z-index: 5;
  inset-block-start: calc(100% + 6px);
  inset-inline-end: 0;
  inline-size: max-content;
  display: grid;
  gap: 2px;
  padding: 4px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight), var(--shadow-overlay);
}

.label-options label {
  display: flex;
  align-items: center;
  gap: 8px;
  min-block-size: 28px;
  padding: 0 8px;
  border-radius: 6px;
  font-size: 12.5px;
  color: var(--color-ink-secondary);
  cursor: pointer;
}

.label-options label:hover {
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
}

.label-options input {
  margin: 0;
  accent-color: var(--color-brand);
}

/* 常用实体：幽灵小芯片 */
.shortcuts {
  display: flex;
  flex: 0 0 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  padding: 2px 2px 0;
  color: var(--color-subtle);
  font-size: 11.5px;
}

.shortcuts > span {
  margin-inline-end: 4px;
}

.shortcuts button {
  min-block-size: 22px;
  padding: 0 8px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.shortcuts button:hover {
  border-color: var(--color-line-hover);
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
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
