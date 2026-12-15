<script setup lang="ts">
import { computed } from 'vue'
import { translateGraphType, useI18n } from '../../i18n'
import type { GraphExploreEdge, GraphExploreNode } from '../../types/api'
import { resolveGraphNodeColor, useGraphThemeIsDark } from './GraphCanvas.vue'

const { t } = useI18n()
// 类型圆点与画布共用主题调色板
const isDarkTheme = useGraphThemeIsDark()

const props = defineProps<{
  selectedNode: GraphExploreNode | null
  selectedEdge: GraphExploreEdge | null
  nodes: GraphExploreNode[]
  edges: GraphExploreEdge[]
  centerNodeId: string | null
}>()

const emit = defineEmits<{
  close: []
  'select-node': [id: string]
  'select-edge': [id: string]
  'pivot-search': [label: string, hops: 1 | 2]
}>()

const nodeById = computed(() => {
  const map = new Map<string, GraphExploreNode>()
  for (const node of props.nodes) {
    map.set(node.id, node)
  }
  return map
})

const selectedNodeColor = computed(() =>
  props.selectedNode
    ? resolveGraphNodeColor(props.selectedNode.color, props.selectedNode.type, isDarkTheme.value)
    : '',
)

function endpointColor(id: string): string {
  const node = nodeById.value.get(id)
  return resolveGraphNodeColor(node?.color, node?.type, isDarkTheme.value)
}

const connectedItems = computed(() => {
  const node = props.selectedNode
  if (!node) return []
  return props.edges
    .filter((edge) => edge.source === node.id || edge.target === node.id)
    .map((edge) => {
      const isOutgoing = edge.source === node.id
      const peerId = isOutgoing ? edge.target : edge.source
      const peer = nodeById.value.get(peerId)
      return {
        edge,
        direction: isOutgoing ? '→' : '←',
        peerId,
        peerLabel: peer?.label || peerId,
        peerColor: resolveGraphNodeColor(peer?.color, peer?.type, isDarkTheme.value),
        peerType: peer?.type || '未知',
      }
    })
})
</script>

<template>
  <aside class="graph-inspector" :aria-label="t('graph.inspectorAria')">
    <header class="inspector-head">
      <strong>{{ selectedNode ? t('graph.inspectorNodeTitle') : t('graph.inspectorEdgeTitle') }}</strong>
      <button type="button" class="close-btn" :aria-label="t('graph.inspectorCloseAria')" @click="emit('close')">
        ×
      </button>
    </header>

    <div v-if="selectedNode" class="inspector-body">
      <div class="entity-title">
        <span class="type-dot" :style="{ backgroundColor: selectedNodeColor }" />
        <h3>{{ selectedNode.label }}</h3>
      </div>

      <!-- Linear Issue 属性面板式键值行 -->
      <dl class="meta-pills prop-list">
        <div class="prop-row">
          <dt>{{ t('graph.tooltipType') }}</dt>
          <dd class="meta-pill">
            <span class="type-dot small" :style="{ backgroundColor: selectedNodeColor }" />
            <span>{{ translateGraphType(selectedNode.type) }}</span>
          </dd>
        </div>
        <div class="prop-row" :title="t('graph.inspectorDegree', { degree: selectedNode.degree })">
          <dt>{{ t('graph.tooltipDegree') }}</dt>
          <dd class="meta-pill mono">{{ selectedNode.degree }}</dd>
        </div>
        <div class="prop-row">
          <dt>ID</dt>
          <dd class="meta-pill mono prop-id" :title="selectedNode.id">{{ selectedNode.id }}</dd>
        </div>
        <div v-if="selectedNode.id === centerNodeId" class="prop-row">
          <dt />
          <dd class="meta-pill is-accent">{{ t('graph.inspectorCenterBadge') }}</dd>
        </div>
      </dl>

      <div class="pivot-actions">
        <button type="button" @click="emit('pivot-search', selectedNode.label, 1)">
          {{ t('graph.inspectorPivot1') }}
        </button>
        <button type="button" class="secondary" @click="emit('pivot-search', selectedNode.label, 2)">
          {{ t('graph.inspectorPivot2') }}
        </button>
      </div>

      <section class="inspector-section">
        <h4>{{ t('graph.inspectorSummaryHeading') }}</h4>
        <p class="description-text">
          {{ selectedNode.description || t('graph.inspectorNoSummary') }}
        </p>
      </section>

      <section class="inspector-section">
        <h4>{{ t('graph.inspectorNeighbors', { count: connectedItems.length }) }}</h4>
        <ul v-if="connectedItems.length" class="neighbor-list">
          <li v-for="item in connectedItems" :key="`${item.edge.id}-${item.peerId}`">
            <button type="button" class="neighbor-btn" :title="translateGraphType(item.peerType)" @click="emit('select-node', item.peerId)">
              <span class="neighbor-main">
                <span class="type-dot small" :style="{ backgroundColor: item.peerColor }" />
                <span class="neighbor-name">{{ item.peerLabel }}</span>
              </span>
              <span class="neighbor-rel">{{ item.direction }} {{ item.edge.label }}</span>
            </button>
          </li>
        </ul>
        <p v-else class="empty-note">{{ t('graph.inspectorNoNeighbors') }}</p>
      </section>
    </div>

    <div v-else-if="selectedEdge" class="inspector-body">
      <div class="edge-endpoints">
        <button type="button" class="endpoint-chip" @click="emit('select-node', selectedEdge.source)">
          <span class="type-dot small" :style="{ backgroundColor: endpointColor(selectedEdge.source) }" />
          <span>{{ nodeById.get(selectedEdge.source)?.label || selectedEdge.source }}</span>
        </button>
        <span class="edge-arrow" aria-hidden="true">→</span>
        <button type="button" class="endpoint-chip" @click="emit('select-node', selectedEdge.target)">
          <span class="type-dot small" :style="{ backgroundColor: endpointColor(selectedEdge.target) }" />
          <span>{{ nodeById.get(selectedEdge.target)?.label || selectedEdge.target }}</span>
        </button>
      </div>

      <dl class="meta-pills prop-list">
        <div class="prop-row">
          <dt>{{ t('graph.tooltipRelation') }}</dt>
          <dd class="meta-pill is-accent">{{ selectedEdge.label }}</dd>
        </div>
        <div class="prop-row" :title="t('graph.inspectorEdgeWeight', { weight: selectedEdge.weight })">
          <dt>{{ t('graph.tooltipWeight') }}</dt>
          <dd class="meta-pill mono">{{ selectedEdge.weight }}</dd>
        </div>
        <div class="prop-row">
          <dt>ID</dt>
          <dd class="meta-pill mono prop-id" :title="selectedEdge.id">{{ selectedEdge.id }}</dd>
        </div>
      </dl>

      <section class="inspector-section">
        <h4>{{ t('graph.inspectorEdgeHeading') }}</h4>
        <p class="description-text">
          {{ selectedEdge.description || t('graph.inspectorNoEdgeDesc') }}
        </p>
      </section>
    </div>
  </aside>
</template>

<style scoped>
/* Linear「Issue 属性面板」风格的实体详情 */
.graph-inspector {
  display: flex;
  flex-direction: column;
  min-inline-size: 0;
  max-block-size: clamp(460px, 64vh, 760px);
  max-block-size: clamp(460px, 64dvh, 760px);
  border-inline-start: 1px solid var(--color-line);
  background: var(--color-surface);
}

.inspector-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-block-size: 40px;
  padding: 0 8px 0 14px;
  border-block-end: 1px solid var(--color-line);
}

.inspector-head strong {
  color: var(--color-muted);
  font-size: 12px;
  font-weight: 500;
}

.close-btn {
  display: grid;
  place-items: center;
  inline-size: 26px;
  block-size: 26px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-subtle);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  transition: background-color 0.12s ease, color 0.12s ease;
}

.close-btn:hover {
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
}

.close-btn:focus-visible,
.pivot-actions button:focus-visible,
.neighbor-btn:focus-visible,
.endpoint-chip:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--color-focus);
}

.inspector-body {
  flex: 1;
  overflow-y: auto;
  display: grid;
  align-content: start;
  gap: 16px;
  padding: 14px;
}

.entity-title {
  display: flex;
  align-items: flex-start;
  gap: 9px;
}

.entity-title h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.01em;
  line-height: 1.4;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.type-dot {
  flex: none;
  margin-block-start: 6px;
  inline-size: 9px;
  block-size: 9px;
  border-radius: 50%;
}

.type-dot.small {
  margin-block-start: 0;
  inline-size: 7px;
  block-size: 7px;
}

/* 键值属性行 */
.meta-pills.prop-list {
  display: grid;
  gap: 2px;
  margin: 0;
  padding-block: 2px;
}

.prop-row {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  align-items: center;
  min-block-size: 30px;
}

.prop-row dt {
  color: var(--color-subtle);
  font-size: 12px;
  font-weight: 500;
}

.prop-row dd {
  margin: 0;
}

.meta-pill {
  display: inline-flex;
  align-items: center;
  justify-self: start;
  gap: 6px;
  max-inline-size: 100%;
  min-block-size: 24px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
  font-weight: 500;
  transition: background-color 0.12s ease;
}

.prop-row:hover .meta-pill {
  background: var(--color-rail-hover-bg);
}

.meta-pill.mono {
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.prop-id {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 24px;
  color: var(--color-muted);
}

.meta-pill.is-accent {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.inspector-section {
  display: grid;
  gap: 6px;
  padding-block-start: 14px;
  border-block-start: 1px solid var(--color-line);
}

.inspector-section h4 {
  margin: 0;
  color: var(--color-subtle);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.description-text,
.empty-note {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-ink-secondary);
  overflow-wrap: anywhere;
}

.empty-note {
  color: var(--color-muted);
  font-size: 12.5px;
}

/* 操作按钮：主按钮反色 + 次级发丝线按钮 */
.pivot-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.pivot-actions button {
  flex: 1 1 120px;
  min-block-size: 30px;
  padding: 0 10px;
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

.pivot-actions button:hover {
  background: var(--color-cta-hover);
}

.pivot-actions button.secondary {
  border-color: var(--color-line-strong);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink-secondary);
}

.pivot-actions button.secondary:hover {
  border-color: var(--color-line-hover);
  background: var(--color-surface-muted);
  color: var(--color-ink);
}

/* 关联实体：紧凑行，hover 微亮 */
.neighbor-list {
  display: grid;
  gap: 1px;
  margin: 0 -6px;
  padding: 0;
  list-style: none;
}

.neighbor-btn {
  width: 100%;
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
  min-block-size: 32px;
  padding: 0 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.neighbor-btn:hover {
  background: var(--color-rail-hover-bg);
}

.neighbor-main {
  display: flex;
  min-inline-size: 0;
  align-items: center;
  gap: 8px;
}

.neighbor-name {
  overflow: hidden;
  color: var(--color-ink-secondary);
  font-size: 12.5px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.neighbor-btn:hover .neighbor-name {
  color: var(--color-ink);
}

.neighbor-rel {
  max-inline-size: 120px;
  overflow: hidden;
  color: var(--color-subtle);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.edge-endpoints {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.endpoint-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-inline-size: 100%;
  min-block-size: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
  font-size: 12.5px;
  font-weight: 500;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
  transition: border-color 0.12s ease, background-color 0.12s ease;
}

.endpoint-chip:hover {
  border-color: var(--color-line-hover);
  background: var(--color-surface-muted);
}

.edge-arrow {
  color: var(--color-subtle);
  font-family: var(--font-mono);
}

@media (max-width: 960px) {
  .graph-inspector {
    max-block-size: 420px;
    border-inline-start: 0;
    border-block-start: 1px solid var(--color-line);
  }
}
</style>
