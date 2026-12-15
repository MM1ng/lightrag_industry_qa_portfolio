<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { translateGraphType, useI18n } from '../../i18n'
import type { GraphExploreEdge, GraphExploreNode } from '../../types/api'
import { resolveGraphNodeColor, useGraphThemeIsDark } from './GraphCanvas.vue'

const { t } = useI18n()
// 类型圆点与画布共用主题调色板
const isDarkTheme = useGraphThemeIsDark()

const props = defineProps<{
  nodes: GraphExploreNode[]
  edges: GraphExploreEdge[]
}>()

const emit = defineEmits<{
  'locate-node': [id: string]
  'locate-edge': [id: string]
}>()

const activeTab = shallowRef<'entities' | 'relationships'>('entities')
const filterText = shallowRef('')
const nodeSortKey = shallowRef<'degree' | 'label' | 'type'>('degree')
const nodeSortAsc = shallowRef(false)
const edgeSortKey = shallowRef<'weight' | 'source' | 'label'>('weight')
const edgeSortAsc = shallowRef(false)
const pageSize = 50
const currentPage = shallowRef(1)

watch([activeTab, filterText, () => props.nodes, () => props.edges], () => {
  currentPage.value = 1
})

const nodeLabelMap = computed(() => {
  const map = new Map<string, string>()
  for (const n of props.nodes) map.set(n.id, n.label)
  return map
})

const filteredNodes = computed(() => {
  const needle = filterText.value.trim().toLowerCase()
  const base = needle
    ? props.nodes.filter(
        (n) =>
          n.label.toLowerCase().includes(needle)
          || n.type.toLowerCase().includes(needle)
          || n.description.toLowerCase().includes(needle),
      )
    : [...props.nodes]

  return base.sort((a, b) => {
    const dir = nodeSortAsc.value ? 1 : -1
    if (nodeSortKey.value === 'degree') return (a.degree - b.degree) * dir
    if (nodeSortKey.value === 'type') return a.type.localeCompare(b.type) * dir
    return a.label.localeCompare(b.label) * dir
  })
})

const filteredEdges = computed(() => {
  const needle = filterText.value.trim().toLowerCase()
  const base = needle
    ? props.edges.filter((e) => {
        const src = (nodeLabelMap.value.get(e.source) || e.source).toLowerCase()
        const tgt = (nodeLabelMap.value.get(e.target) || e.target).toLowerCase()
        return (
          src.includes(needle)
          || tgt.includes(needle)
          || e.label.toLowerCase().includes(needle)
          || e.description.toLowerCase().includes(needle)
        )
      })
    : [...props.edges]

  return base.sort((a, b) => {
    const dir = edgeSortAsc.value ? 1 : -1
    if (edgeSortKey.value === 'weight') return (a.weight - b.weight) * dir
    if (edgeSortKey.value === 'label') return a.label.localeCompare(b.label) * dir
    return a.source.localeCompare(b.source) * dir
  })
})

const totalRows = computed(() =>
  activeTab.value === 'entities' ? filteredNodes.value.length : filteredEdges.value.length,
)
const totalPages = computed(() => Math.max(1, Math.ceil(totalRows.value / pageSize)))
const safePage = computed(() => Math.min(currentPage.value, totalPages.value))
const pagedNodes = computed(() => {
  const start = (safePage.value - 1) * pageSize
  return filteredNodes.value.slice(start, start + pageSize)
})
const pagedEdges = computed(() => {
  const start = (safePage.value - 1) * pageSize
  return filteredEdges.value.slice(start, start + pageSize)
})

function toggleNodeSort(key: 'degree' | 'label' | 'type') {
  if (nodeSortKey.value === key) {
    nodeSortAsc.value = !nodeSortAsc.value
  } else {
    nodeSortKey.value = key
    nodeSortAsc.value = key !== 'degree'
  }
}

function toggleEdgeSort(key: 'weight' | 'source' | 'label') {
  if (edgeSortKey.value === key) {
    edgeSortAsc.value = !edgeSortAsc.value
  } else {
    edgeSortKey.value = key
    edgeSortAsc.value = key !== 'weight'
  }
}
</script>

<template>
  <section class="graph-tables" :aria-label="t('graph.tablesAria')">
    <header class="tables-toolbar">
      <div class="table-tabs" role="tablist">
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'entities'"
          :class="{ active: activeTab === 'entities' }"
          @click="activeTab = 'entities'"
        >
          {{ t('graph.entitiesTab', { count: filteredNodes.length }) }}
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'relationships'"
          :class="{ active: activeTab === 'relationships' }"
          @click="activeTab = 'relationships'"
        >
          {{ t('graph.relationshipsTab', { count: filteredEdges.length }) }}
        </button>
      </div>

      <input
        v-model="filterText"
        type="search"
        class="table-filter"
        :placeholder="t('graph.tableFilterPlaceholder')"
        :aria-label="t('graph.tableFilterAria')"
      />
    </header>

    <div class="table-scroll">
      <table v-if="activeTab === 'entities'" class="data-table">
        <thead>
          <tr>
            <th>
              <button type="button" class="sort-btn" @click="toggleNodeSort('label')">
                {{ t('graph.colEntityName') }} {{ nodeSortKey === 'label' ? (nodeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th>
              <button type="button" class="sort-btn" @click="toggleNodeSort('type')">
                {{ t('graph.colType') }} {{ nodeSortKey === 'type' ? (nodeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th class="num">
              <button type="button" class="sort-btn" @click="toggleNodeSort('degree')">
                {{ t('graph.colDegree') }} {{ nodeSortKey === 'degree' ? (nodeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th>{{ t('graph.colEntityDesc') }}</th>
            <th class="actions">{{ t('graph.colLocate') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="node in pagedNodes" :key="node.id">
            <td class="primary-cell">
              <span class="dot" :style="{ backgroundColor: resolveGraphNodeColor(node.color, node.type, isDarkTheme) }" />
              <span>{{ node.label }}</span>
            </td>
            <td><span class="type-pill">{{ translateGraphType(node.type) }}</span></td>
            <td class="num mono">{{ node.degree }}</td>
            <td class="desc-cell" :title="node.description || undefined">{{ node.description || '—' }}</td>
            <td class="actions">
              <button type="button" class="locate-btn" @click="emit('locate-node', node.id)">
                {{ t('graph.locateNode') }}
              </button>
            </td>
          </tr>
          <tr v-if="!filteredNodes.length">
            <td colspan="5" class="empty-row">{{ t('graph.emptyEntities') }}</td>
          </tr>
        </tbody>
      </table>

      <table v-else class="data-table">
        <thead>
          <tr>
            <th>
              <button type="button" class="sort-btn" @click="toggleEdgeSort('source')">
                {{ t('graph.colSource') }} {{ edgeSortKey === 'source' ? (edgeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th>
              <button type="button" class="sort-btn" @click="toggleEdgeSort('label')">
                {{ t('graph.colRelation') }} {{ edgeSortKey === 'label' ? (edgeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th>{{ t('graph.colTarget') }}</th>
            <th class="num">
              <button type="button" class="sort-btn" @click="toggleEdgeSort('weight')">
                {{ t('graph.colWeight') }} {{ edgeSortKey === 'weight' ? (edgeSortAsc ? '↑' : '↓') : '' }}
              </button>
            </th>
            <th>{{ t('graph.colRelationDesc') }}</th>
            <th class="actions">{{ t('graph.colLocate') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="edge in pagedEdges" :key="edge.id">
            <td class="primary-cell">{{ nodeLabelMap.get(edge.source) || edge.source }}</td>
            <td><span class="rel-pill">{{ edge.label }}</span></td>
            <td class="primary-cell">{{ nodeLabelMap.get(edge.target) || edge.target }}</td>
            <td class="num mono">{{ edge.weight }}</td>
            <td class="desc-cell" :title="edge.description || undefined">{{ edge.description || '—' }}</td>
            <td class="actions">
              <button type="button" class="locate-btn" @click="emit('locate-edge', edge.id)">
                {{ t('graph.locateEdge') }}
              </button>
            </td>
          </tr>
          <tr v-if="!filteredEdges.length">
            <td colspan="6" class="empty-row">{{ t('graph.emptyEdges') }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <footer v-if="totalRows > pageSize" class="tables-pagination">
      <button type="button" class="page-btn" :disabled="safePage <= 1" @click="currentPage = safePage - 1">
        {{ t('graph.tablePrev') }}
      </button>
      <span class="page-meta">{{ t('graph.tablePagination', { page: safePage, totalPages, total: totalRows }) }}</span>
      <button type="button" class="page-btn" :disabled="safePage >= totalPages" @click="currentPage = safePage + 1">
        {{ t('graph.tableNext') }}
      </button>
    </footer>
  </section>
</template>

<style scoped>
/* Linear Issues 列表风格数据表 */
.graph-tables {
  display: grid;
  background: var(--color-surface);
}

.tables-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-block-end: 1px solid var(--color-line);
}

/* segmented control */
.table-tabs {
  display: inline-flex;
  gap: 1px;
  padding: 2px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.table-tabs button {
  min-block-size: 24px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.table-tabs button:hover {
  color: var(--color-ink-secondary);
}

.table-tabs button.active {
  border-color: var(--color-line-strong);
  background: var(--color-surface-muted);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
}

.table-filter {
  flex: 1 1 220px;
  max-inline-size: 320px;
  min-block-size: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-ink);
  font-size: 12.5px;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}

.table-filter::placeholder {
  color: var(--color-subtle);
}

.table-filter:hover {
  border-color: var(--color-line-strong);
}

.table-filter:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 2px var(--color-focus);
}

.table-scroll {
  max-block-size: clamp(400px, 58vh, 680px);
  overflow: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

/* 表头：小号大写灰字 */
.data-table thead th {
  position: sticky;
  top: 0;
  z-index: 1;
  block-size: 32px;
  padding: 0 12px;
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface);
  text-align: left;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  white-space: nowrap;
}

/* 紧凑行：约 38px */
.data-table tbody td {
  block-size: 38px;
  padding: 0 12px;
  border-block-end: 1px solid var(--color-line);
  color: var(--color-ink-secondary);
  vertical-align: middle;
}

.data-table tbody tr {
  transition: background-color 0.1s ease;
}

.data-table tbody tr:hover {
  background: var(--color-rail-hover-bg);
}

.data-table tbody tr:last-child td {
  border-block-end: 0;
}

.sort-btn {
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  letter-spacing: inherit;
  text-transform: inherit;
  cursor: pointer;
}

.sort-btn:hover {
  color: var(--color-ink-secondary);
}

.sort-btn:focus-visible,
.table-tabs button:focus-visible,
.locate-btn:focus-visible,
.page-btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--color-focus);
}

.primary-cell {
  max-inline-size: 280px;
  overflow: hidden;
  color: var(--color-ink);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dot {
  display: inline-block;
  inline-size: 7px;
  block-size: 7px;
  margin-inline-end: 8px;
  border-radius: 50%;
  vertical-align: 1px;
}

.type-pill,
.rel-pill {
  display: inline-flex;
  align-items: center;
  min-block-size: 20px;
  padding: 0 7px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 500;
  white-space: nowrap;
}

.rel-pill {
  border-color: var(--color-line-strong);
  color: var(--color-ink-secondary);
}

.desc-cell {
  max-inline-size: 420px;
  overflow: hidden;
  color: var(--color-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.num {
  text-align: right;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

th.num {
  font-family: inherit;
  font-size: 11px;
}

.actions {
  text-align: right;
  white-space: nowrap;
}

.locate-btn {
  min-block-size: 24px;
  padding: 0 8px;
  border: 1px solid var(--color-line);
  border-radius: 6px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s ease, background-color 0.12s ease, color 0.12s ease;
}

.data-table tbody tr:hover .locate-btn {
  border-color: var(--color-line-strong);
  color: var(--color-ink-secondary);
}

.locate-btn:hover {
  border-color: var(--color-line-hover) !important;
  background: var(--color-surface-muted);
  color: var(--color-ink) !important;
}

.empty-row {
  block-size: 120px !important;
  text-align: center;
  color: var(--color-muted) !important;
}

.tables-pagination {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 8px 10px;
  border-block-start: 1px solid var(--color-line);
}

.page-meta {
  color: var(--color-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.page-btn {
  min-block-size: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s ease, color 0.12s ease;
}

.page-btn:hover:not(:disabled) {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.page-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>
