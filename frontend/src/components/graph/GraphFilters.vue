<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useSessionStore } from '../../app/stores/session'

const showNodeLabels = defineModel<boolean>('showNodeLabels', { required: true })
const showEdgeLabels = defineModel<boolean>('showEdgeLabels', { required: true })
const emit = defineEmits<{ overview: []; search: [query: string, hops: 1 | 2] }>()

const session = useSessionStore()
const query = shallowRef('')
const hops = shallowRef<1 | 2>(1)
const shortcuts = computed(() => {
  const matched = session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)
  const name = matched?.name ?? ''
  if (/(超聚变|xfusion|fusion|服务器|算力|白皮书)/i.test(name)) {
    return ['FusionServer', 'GPU', '液冷', 'iBMC']
  }
  return ['离心泵', '轴承', '机械密封', '振动']
})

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
    <form class="search-tools" role="search" aria-label="搜索知识图谱" @submit.prevent="search()">
      <div class="search-field">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
          <circle cx="10.5" cy="10.5" r="5.5" />
          <path d="m15 15 4 4" />
        </svg>
        <input v-model="query" type="search" aria-label="搜索实体或概念" placeholder="搜索产品型号、组件或技术概念…" maxlength="200" />
      </div>
      <button class="search-action" type="submit">搜索</button>
    </form>

    <div class="view-tools">
      <label class="hop-field">
        <span>搜索范围</span>
        <select v-model="hops">
          <option :value="1">1 跳</option>
          <option :value="2">2 跳</option>
        </select>
      </label>

      <button class="overview-action" type="button" @click="overview">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
          <path d="M9 4H4v5m11-5h5v5m0 6v5h-5M4 15v5h5" />
          <circle cx="12" cy="12" r="3" />
        </svg>
        全局概览
      </button>

      <details class="display-settings">
        <summary>显示设置</summary>
        <div class="label-options">
          <label><input v-model="showNodeLabels" type="checkbox" /> 节点标签</label>
          <label><input v-model="showEdgeLabels" type="checkbox" /> 关系标签</label>
        </div>
      </details>
    </div>

    <div class="shortcuts">
      <span>常用实体：</span>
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
  flex: 1 1 320px;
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
  cursor: pointer;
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
  transition: background-color 0.14s ease, color 0.14s ease;
}

.shortcuts button:hover {
  background: var(--color-brand-soft-hover);
}

@container graph-tools (inline-size < 420px) {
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
