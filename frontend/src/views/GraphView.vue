<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { apiClient, ApiClientError } from '../api/client'
import { useSessionStore } from '../app/stores/session'
import GraphCanvas, { resolveGraphNodeColor, useGraphThemeIsDark } from '../components/graph/GraphCanvas.vue'
import GraphDataTables from '../components/graph/GraphDataTables.vue'
import GraphFilters, { type GraphViewMode } from '../components/graph/GraphFilters.vue'
import GraphInspector from '../components/graph/GraphInspector.vue'
import NativeGraphFrame from '../components/graph/NativeGraphFrame.vue'
import { translateGraphType, useI18n } from '../i18n'
import type { GraphExplorePayload } from '../types/api'

const { t } = useI18n()

const session = useSessionStore()
// 图例圆点与画布共用同一套主题调色板
const isDarkTheme = useGraphThemeIsDark()
const query = shallowRef('')
const hops = shallowRef<1 | 2>(1)
const limit = shallowRef(80)
const viewMode = shallowRef<GraphViewMode>('2d')
const showNodeLabels = shallowRef(true)
const showEdgeLabels = shallowRef(false)

const activeTypeFilter = shallowRef<string | null>(null)
const selectedNodeId = shallowRef<string | null>(null)
const selectedEdgeId = shallowRef<string | null>(null)

const loadState = shallowRef<'loading' | 'success' | 'empty' | 'error'>('loading')
const errorMessage = shallowRef('')
const attempt = shallowRef(0)
const exploreData = shallowRef<GraphExplorePayload | null>(null)

const kbId = computed(() => session.activeKnowledgeBaseId || '')

const nativeGraphUrl = computed(() => {
  if (!kbId.value) return ''
  const nativeLimit = limit.value <= 0 ? 150 : Math.min(limit.value, 150)
  const params = new URLSearchParams({
    limit: String(nativeLimit),
    hops: String(hops.value),
    show_node_labels: String(showNodeLabels.value),
    show_edge_labels: String(showEdgeLabels.value),
  })
  if (query.value) params.set('query', query.value)
  return `/v1/knowledge-bases/${encodeURIComponent(kbId.value)}/graph/native?${params.toString()}`
})

const allNodes = computed(() => exploreData.value?.nodes ?? [])
const allEdges = computed(() => exploreData.value?.edges ?? [])
const graphStats = computed(() => exploreData.value?.stats ?? null)

const typeLegend = computed(() => {
  const counts = new Map<string, { type: string; color: string; count: number }>()
  for (const node of allNodes.value) {
    const existing = counts.get(node.type)
    if (existing) {
      existing.count += 1
    } else {
      counts.set(node.type, { type: node.type, color: resolveGraphNodeColor(node.color, node.type, isDarkTheme.value), count: 1 })
    }
  }
  return [...counts.values()].sort((a, b) => b.count - a.count)
})

const filteredNodes = computed(() => {
  if (!activeTypeFilter.value) return allNodes.value
  return allNodes.value.filter((n) => n.type === activeTypeFilter.value)
})

const visibleNodeIds = computed(() => new Set(filteredNodes.value.map((n) => n.id)))

const filteredEdges = computed(() => {
  if (!activeTypeFilter.value) return allEdges.value
  const allowed = visibleNodeIds.value
  return allEdges.value.filter((e) => allowed.has(e.source) && allowed.has(e.target))
})

const selectedNode = computed(() =>
  selectedNodeId.value ? allNodes.value.find((n) => n.id === selectedNodeId.value) ?? null : null,
)

const selectedEdge = computed(() =>
  selectedEdgeId.value ? allEdges.value.find((e) => e.id === selectedEdgeId.value) ?? null : null,
)

const isFullOverview = computed(() =>
  !query.value
  && Boolean(graphStats.value)
  && (limit.value === 0 || graphStats.value!.node_count >= graphStats.value!.total_node_count),
)
const hasSelection = computed(() => Boolean(selectedNode.value || selectedEdge.value))
const isExploreMode = computed(() => viewMode.value !== 'native')
let lastExploreKey = ''

watch(
  [kbId, query, hops, limit, isExploreMode, attempt],
  async ([activeKb, currentQuery, currentHops, currentLimit, exploreActive, currentAttempt], _prev, onCleanup) => {
    if (!activeKb || !exploreActive) return

    const fetchKey = `${activeKb}|${currentQuery}|${currentHops}|${currentLimit}|${currentAttempt}`
    if (fetchKey === lastExploreKey && exploreData.value && loadState.value === 'success') {
      return
    }

    const controller = new AbortController()
    onCleanup(() => controller.abort())
    loadState.value = 'loading'
    errorMessage.value = ''

    try {
      const payload = await apiClient.exploreGraph(activeKb, {
        query: currentQuery || undefined,
        hops: currentHops,
        limit: currentLimit,
        signal: controller.signal,
      })
      if (controller.signal.aborted) return

      lastExploreKey = fetchKey
      exploreData.value = payload
      activeTypeFilter.value = null
      selectedEdgeId.value = null
      selectedNodeId.value = payload.stats.center_node_id ?? null

      loadState.value = payload.nodes.length === 0 ? 'empty' : 'success'
    } catch (error) {
      if (controller.signal.aborted) return
      if (error instanceof ApiClientError) {
        if (error.status >= 500) errorMessage.value = t('graph.nativeNotReady')
        else if (error.status === 404) errorMessage.value = t('graph.nativeNotFound')
        else errorMessage.value = error.message || t('graph.nativeBadRequest')
      } else {
        errorMessage.value = t('graph.nativeNetworkError')
      }
      loadState.value = 'error'
    }
  },
  { immediate: true },
)

function loadOverview() {
  query.value = ''
  hops.value = 1
  activeTypeFilter.value = null
  selectedNodeId.value = null
  selectedEdgeId.value = null
}

function search(value: string, nextHops: 1 | 2) {
  query.value = value
  hops.value = nextHops
  activeTypeFilter.value = null
}

function toggleTypeFilter(type: string) {
  activeTypeFilter.value = activeTypeFilter.value === type ? null : type
}

function selectNode(id: string) {
  selectedEdgeId.value = null
  selectedNodeId.value = id
}

function selectEdge(id: string) {
  selectedNodeId.value = null
  selectedEdgeId.value = id
}

function clearSelection() {
  selectedNodeId.value = null
  selectedEdgeId.value = null
}

function locateNodeFromTable(id: string) {
  activeTypeFilter.value = null
  selectNode(id)
  if (viewMode.value === 'table') {
    viewMode.value = '2d'
  }
}

function locateEdgeFromTable(id: string) {
  activeTypeFilter.value = null
  selectEdge(id)
  if (viewMode.value === 'table') {
    viewMode.value = '2d'
  }
}
</script>

<template>
  <section class="graph-view">
    <header class="graph-intro">
      <div>
        <div class="graph-kicker mono">
          <span aria-hidden="true" />
          {{ t('graph.kickerWorkbench') }} <span aria-hidden="true">/</span> {{ t('graph.kickerTitle') }}
        </div>
        <h1>{{ t('graph.title') }}</h1>
        <p>{{ t('graph.subtitle') }}</p>
      </div>
      <svg class="graph-motif" viewBox="0 0 310 122" fill="none" aria-hidden="true">
        <path d="M9 69h50l34 28h47l29-36h48l37-40h50M59 69l32-44h47l31 36m48 0 35 37h52" stroke="currentColor" />
        <circle cx="169" cy="61" r="25" stroke="currentColor" stroke-dasharray="2 5" />
        <path d="M169 22v14m0 50v14m-39-39h14m50 0h14" stroke="currentColor" />
        <g class="motif-nodes" stroke="currentColor">
          <circle cx="59" cy="69" r="4" />
          <circle cx="93" cy="97" r="3" />
          <circle cx="91" cy="25" r="3" />
          <circle cx="217" cy="61" r="5" />
          <circle cx="254" cy="21" r="3" />
          <circle cx="252" cy="98" r="3" />
        </g>
        <circle cx="169" cy="61" r="7" fill="currentColor" />
      </svg>
    </header>

    <section class="graph-workspace" aria-labelledby="graph-result">
      <GraphFilters
        v-if="kbId"
        v-model:show-node-labels="showNodeLabels"
        v-model:show-edge-labels="showEdgeLabels"
        v-model:view-mode="viewMode"
        v-model:limit="limit"
        :active-query="query"
        :active-hops="hops"
        @overview="loadOverview"
        @search="search"
      />

      <div class="graph-caption">
        <div class="graph-result">
          <span class="result-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <path d="m7.5 10 4.3-4.8 4.9 8.6M8.1 11.5l8 3.2M6.5 13.2V19" />
              <circle cx="6.5" cy="11.5" r="1.8" />
              <circle cx="12" cy="4.8" r="1.8" />
              <circle cx="17.7" cy="15.4" r="1.8" />
              <circle cx="6.5" cy="19.5" r="1.8" />
            </svg>
          </span>
          <div aria-live="polite">
            <h2 id="graph-result">{{ query || t('graph.overviewHeading') }}</h2>
            <p v-if="viewMode !== 'native' && graphStats && loadState === 'success'">
              {{
                query
                  ? t('graph.statsNeighborhood', { hops, nodes: filteredNodes.length, totalNodes: graphStats.total_node_count, edges: filteredEdges.length, totalEdges: graphStats.total_edge_count })
                  : t(isFullOverview ? 'graph.statsFull' : 'graph.statsOverview', { nodes: filteredNodes.length, totalNodes: graphStats.total_node_count, edges: filteredEdges.length, totalEdges: graphStats.total_edge_count })
              }}
            </p>
            <p v-else>{{ query ? t('graph.statsFallbackNeighborhood', { hops }) : t('graph.statsFallbackOverview') }}</p>
          </div>
        </div>
        <span class="graph-scope">{{ t('graph.readonly') }}</span>
      </div>

      <div
        v-if="kbId && viewMode !== 'native' && loadState === 'success' && typeLegend.length"
        class="legend-bar"
        role="group"
        :aria-label="t('graph.legendAria')"
      >
        <span class="legend-title">{{ t('graph.legendLabel') }}</span>
        <button
          v-for="item in typeLegend"
          :key="item.type"
          type="button"
          class="legend-pill"
          :class="{ active: activeTypeFilter === item.type }"
          :aria-pressed="activeTypeFilter === item.type"
          @click="toggleTypeFilter(item.type)"
        >
          <span class="legend-dot" :style="{ backgroundColor: item.color }" />
          <span>{{ translateGraphType(item.type) }}</span>
          <span class="legend-count mono">{{ item.count }}</span>
        </button>
        <button v-if="activeTypeFilter" type="button" class="legend-reset" @click="activeTypeFilter = null">
          {{ t('graph.legendReset') }}
        </button>
      </div>

      <p v-if="!kbId" class="empty-graph">{{ t('graph.emptyKb') }}</p>

      <NativeGraphFrame v-else-if="viewMode === 'native'" :src="nativeGraphUrl" />

      <div v-else-if="loadState !== 'success'" class="graph-state" :class="`graph-state--${loadState}`">
        <div class="state-message" role="status">
          <span class="state-icon">
            <svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
              <path d="m10 30 14-18 14 18M13 32h22m-11-17v21" />
              <circle cx="24" cy="10" r="4" />
              <circle cx="10" cy="32" r="4" />
              <circle cx="38" cy="32" r="4" />
              <circle cx="24" cy="39" r="3" />
            </svg>
          </span>
          <strong>{{ loadState === 'loading' ? t('graph.stateLoadingTitle') : loadState === 'empty' ? t('graph.stateEmptyTitle') : t('graph.stateErrorTitle') }}</strong>
          <p>
            {{
              loadState === 'loading'
                ? t('graph.stateLoadingMsg')
                : loadState === 'empty'
                  ? t('graph.stateEmptyMsg')
                  : errorMessage || t('graph.stateErrorDefault')
            }}
          </p>
        </div>
        <div v-if="loadState !== 'loading'" class="state-actions">
          <button type="button" class="primary" @click="attempt++">{{ t('topbar.retry') }}</button>
          <button v-if="query" type="button" class="secondary" @click="loadOverview">{{ t('graph.returnOverview') }}</button>
        </div>
      </div>

      <GraphDataTables
        v-else-if="viewMode === 'table'"
        :nodes="filteredNodes"
        :edges="filteredEdges"
        @locate-node="locateNodeFromTable"
        @locate-edge="locateEdgeFromTable"
      />

      <div v-else class="graph-stage" :class="{ 'has-inspector': hasSelection }">
        <GraphCanvas
          :nodes="filteredNodes"
          :edges="filteredEdges"
          :mode="viewMode === '3d' ? '3d' : '2d'"
          :selected-node-id="selectedNodeId"
          :selected-edge-id="selectedEdgeId"
          :center-node-id="graphStats?.center_node_id ?? null"
          :show-node-labels="showNodeLabels"
          :show-edge-labels="showEdgeLabels"
          @select-node="selectNode"
          @select-edge="selectEdge"
          @clear-selection="clearSelection"
          @pivot-node="(label) => search(label, 1)"
        />
        <GraphInspector
          v-if="hasSelection"
          :selected-node="selectedNode"
          :selected-edge="selectedEdge"
          :nodes="allNodes"
          :edges="allEdges"
          :center-node-id="graphStats?.center_node_id ?? null"
          @close="clearSelection"
          @select-node="selectNode"
          @select-edge="selectEdge"
          @pivot-search="search"
        />
      </div>

      <footer v-if="kbId" class="graph-hint">
        <template v-if="viewMode === '2d'">
          {{ t('graph.hint2d') }}
        </template>
        <template v-else-if="viewMode === '3d'">
          {{ t('graph.hint3d') }}
        </template>
        <template v-else-if="viewMode === 'table'">
          {{ t('graph.hintTable') }}
        </template>
        <template v-else>
          {{ t('graph.hintNative') }}{{ limit === 0 || limit > 150 ? ` · ${t('graph.nativeCapNote')}` : '' }}
        </template>
      </footer>
    </section>
  </section>
</template>

<style scoped>
:global(body:has(.graph-view)) {
  min-inline-size: 0;
}

.graph-view {
  margin-inline: auto;
}

/* 页头：Linear 式克制标题区，无渐变光晕 */
.graph-intro {
  position: relative;
  isolation: isolate;
  padding: 4px 2px 0;
  margin-block-end: 14px;
  overflow: hidden;
}

.graph-kicker {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.graph-kicker span:first-child {
  inline-size: 6px;
  block-size: 6px;
  border-radius: 50%;
  background: var(--color-brand);
}

.graph-kicker span:not(:first-child) {
  color: var(--color-subtle);
}

.graph-intro h1 {
  margin: 6px 0 4px;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.015em;
  line-height: 1.3;
  color: var(--color-ink);
}

.graph-intro p {
  margin: 0;
  max-width: 640px;
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.55;
}

.graph-motif {
  position: absolute;
  z-index: -1;
  inset-block: 0;
  inset-inline-end: 8px;
  inline-size: min(28%, 220px);
  block-size: 100%;
  color: var(--color-line-strong);
}

.motif-nodes {
  fill: var(--color-canvas);
}

/* 工作区：发丝线外框 + 顶部微高光 */
.graph-workspace {
  position: relative;
  min-inline-size: 0;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight), var(--shadow-panel);
  overflow: clip;
}

.graph-caption {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px 8px;
}

.graph-result {
  display: flex;
  min-inline-size: 0;
  align-items: center;
  gap: 10px;
}

.result-icon {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 26px;
  block-size: 26px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
}

.result-icon svg {
  inline-size: 15px;
}

.graph-result h2 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.35;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.graph-result p {
  margin: 1px 0 0;
  color: var(--color-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.graph-scope {
  flex: none;
  display: inline-flex;
  align-items: center;
  min-block-size: 22px;
  padding: 0 8px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 500;
}

/* 类型筛选芯片：小号胶囊 + 彩色圆点 + 等宽计数 */
.legend-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 2px 16px 10px;
}

.legend-title {
  margin-inline-end: 2px;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.legend-pill,
.legend-reset {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-block-size: 24px;
  padding: 0 9px 0 8px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: transparent;
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.12s ease, background-color 0.12s ease, color 0.12s ease;
}

.legend-pill:hover {
  border-color: var(--color-line-hover);
  background: var(--color-rail-hover-bg);
  color: var(--color-ink-secondary);
}

.legend-pill.active {
  border-color: var(--color-line-hover);
  background: var(--color-rail-active-bg);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
}

.legend-pill:focus-visible,
.legend-reset:focus-visible,
.state-actions button:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--color-focus);
}

.legend-dot {
  flex: none;
  inline-size: 7px;
  block-size: 7px;
  border-radius: 50%;
}

.legend-count {
  color: var(--color-subtle);
  font-family: var(--font-mono);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.legend-pill.active .legend-count {
  color: var(--color-muted);
}

.legend-reset {
  border-style: dashed;
  color: var(--color-muted);
}

.legend-reset:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

/* 内容容器（画布 / 状态 / 数据表 / PyVis）统一细边框圆角 */
.graph-stage,
.graph-state,
.graph-workspace > .graph-tables,
.graph-workspace > .graph-frame {
  margin: 0 8px 8px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  overflow: hidden;
}

.graph-stage {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  background: var(--color-canvas);
}

.graph-stage.has-inspector {
  grid-template-columns: minmax(0, 1fr) 320px;
}

/* 加载 / 空 / 错误：简洁克制 */
.graph-state {
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 14px;
  min-block-size: clamp(380px, 56vh, 720px);
  min-block-size: clamp(380px, 56dvh, 720px);
  padding: 24px;
  background: var(--color-canvas);
  text-align: center;
}

.state-message {
  display: grid;
  justify-items: center;
  gap: 6px;
}

.state-icon {
  display: grid;
  place-items: center;
  width: 40px;
  height: 40px;
  margin-block-end: 4px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-panel);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-muted);
}

.state-icon svg {
  inline-size: 22px;
  block-size: 22px;
}

.graph-state--loading .state-icon svg {
  animation: graph-pulse 1.6s ease-in-out infinite;
}

.graph-state--error .state-icon {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.graph-state strong {
  color: var(--color-ink);
  font-size: 14px;
  font-weight: 600;
}

.graph-state p {
  max-inline-size: 400px;
  margin: 0;
  color: var(--color-muted);
  line-height: 1.55;
  font-size: 12.5px;
}

.state-actions {
  display: flex;
  gap: 8px;
}

.state-actions button {
  min-height: 28px;
  padding-inline: 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-control);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  color: var(--color-cta-ink);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.state-actions button:hover {
  background: var(--color-cta-hover);
}

.state-actions button.secondary {
  border-color: var(--color-line-strong);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
}

.state-actions button.secondary:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.empty-graph {
  display: grid;
  place-items: center;
  min-block-size: 240px;
  padding: 20px;
  margin: 0 8px 8px;
  border: 1px dashed var(--color-line-strong);
  border-radius: var(--radius-panel);
  text-align: center;
  color: var(--color-muted);
  font-size: 13px;
}

.graph-hint {
  padding: 8px 16px;
  border-block-start: 1px solid var(--color-line);
  color: var(--color-subtle);
  font-size: 11.5px;
  line-height: 1.5;
}

@keyframes graph-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.4;
  }
}

@media (prefers-reduced-motion: reduce) {
  .graph-state--loading .state-icon svg {
    animation: none;
  }
}

@media (max-width: 960px) {
  .graph-stage.has-inspector {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 720px) {
  .graph-motif {
    display: none;
  }
}
</style>
