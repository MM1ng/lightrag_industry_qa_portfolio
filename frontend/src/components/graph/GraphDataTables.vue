<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { translateGraphType, useI18n } from '../../i18n'
import type { GraphExploreEdge, GraphExploreNode } from '../../types/api'

const { t } = useI18n()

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
              <span class="dot" :style="{ backgroundColor: node.color || '#6E29F6' }" />
              <span>{{ node.label }}</span>
            </td>
            <td><span class="type-pill">{{ translateGraphType(node.type) }}</span></td>
            <td class="num">{{ node.degree }}</td>
            <td class="desc-cell">{{ node.description || '—' }}</td>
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
            <td class="num">{{ edge.weight }}</td>
            <td class="desc-cell">{{ edge.description || '—' }}</td>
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
.graph-tables {
  display: grid;
  background: var(--color-surface);
}

.tables-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px clamp(16px, 2.2vw, 22px);
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

.table-tabs {
  display: inline-flex;
  padding: 3px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
}

.table-tabs button {
  min-block-size: 30px;
  padding: 0 13px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--color-muted);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.table-tabs button.active {
  background: var(--color-brand-gradient);
  color: #ffffff;
}

.table-filter {
  flex: 1 1 240px;
  max-inline-size: 360px;
  min-block-size: 34px;
  padding: 0 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 13px;
}

.table-scroll {
  max-block-size: clamp(400px, 56vh, 660px);
  overflow: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.data-table thead th {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 10px 14px;
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
  text-align: left;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 700;
  white-space: nowrap;
}

.data-table tbody td {
  padding: 10px 14px;
  border-block-end: 1px solid var(--color-line);
  color: var(--color-ink-secondary);
  vertical-align: top;
}

.data-table tbody tr:hover {
  background: var(--color-hover-row);
}

.sort-btn {
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}

.primary-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: var(--color-ink);
}

.dot {
  flex: none;
  inline-size: 9px;
  block-size: 9px;
  border-radius: 50%;
}

.type-pill,
.rel-pill {
  display: inline-block;
  padding: 2px 9px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 12px;
  white-space: nowrap;
}

.rel-pill {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.desc-cell {
  max-inline-size: 420px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.num {
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.actions {
  text-align: right;
  white-space: nowrap;
}

.locate-btn {
  padding: 4px 10px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.locate-btn:hover {
  background: var(--color-brand-soft-hover);
}

.empty-row {
  padding: 28px !important;
  text-align: center;
  color: var(--color-muted);
}

.tables-pagination {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 10px clamp(16px, 2.2vw, 22px);
  border-block-start: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

.page-meta {
  color: var(--color-muted);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

.page-btn {
  min-block-size: 30px;
  padding: 0 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.page-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
