<script setup lang="ts">
import { computed } from 'vue'
import { translateGraphType, useI18n } from '../../i18n'
import type { GraphExploreEdge, GraphExploreNode } from '../../types/api'

const { t } = useI18n()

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
        peerColor: peer?.color || '#6E29F6',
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
        <span class="type-dot" :style="{ backgroundColor: selectedNode.color || '#6E29F6' }" />
        <h3>{{ selectedNode.label }}</h3>
      </div>

      <div class="meta-pills">
        <span class="meta-pill">{{ translateGraphType(selectedNode.type) }}</span>
        <span class="meta-pill">{{ t('graph.inspectorDegree', { degree: selectedNode.degree }) }}</span>
        <span v-if="selectedNode.id === centerNodeId" class="meta-pill is-accent">{{ t('graph.inspectorCenterBadge') }}</span>
      </div>

      <section class="inspector-section">
        <h4>{{ t('graph.inspectorSummaryHeading') }}</h4>
        <p class="description-text">
          {{ selectedNode.description || t('graph.inspectorNoSummary') }}
        </p>
      </section>

      <div class="pivot-actions">
        <button type="button" @click="emit('pivot-search', selectedNode.label, 1)">
          {{ t('graph.inspectorPivot1') }}
        </button>
        <button type="button" class="secondary" @click="emit('pivot-search', selectedNode.label, 2)">
          {{ t('graph.inspectorPivot2') }}
        </button>
      </div>

      <section class="inspector-section">
        <h4>{{ t('graph.inspectorNeighbors', { count: connectedItems.length }) }}</h4>
        <ul v-if="connectedItems.length" class="neighbor-list">
          <li v-for="item in connectedItems" :key="`${item.edge.id}-${item.peerId}`">
            <button type="button" class="neighbor-btn" @click="emit('select-node', item.peerId)">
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
          {{ nodeById.get(selectedEdge.source)?.label || selectedEdge.source }}
        </button>
        <span class="edge-arrow" aria-hidden="true">→</span>
        <button type="button" class="endpoint-chip" @click="emit('select-node', selectedEdge.target)">
          {{ nodeById.get(selectedEdge.target)?.label || selectedEdge.target }}
        </button>
      </div>

      <div class="meta-pills">
        <span class="meta-pill is-accent">{{ selectedEdge.label }}</span>
        <span class="meta-pill">{{ t('graph.inspectorEdgeWeight', { weight: selectedEdge.weight }) }}</span>
      </div>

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
.graph-inspector {
  display: flex;
  flex-direction: column;
  min-inline-size: 0;
  max-block-size: clamp(440px, 60vh, 720px);
  max-block-size: clamp(440px, 60dvh, 720px);
  border-inline-start: 1px solid var(--color-line);
  background: var(--color-surface);
}

.inspector-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
}

.inspector-head strong {
  font-size: 13.5px;
  color: var(--color-ink);
}

.close-btn {
  display: grid;
  place-items: center;
  inline-size: 28px;
  block-size: 28px;
  border: 1px solid var(--color-line);
  border-radius: 8px;
  background: var(--color-surface);
  color: var(--color-muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.close-btn:hover {
  border-color: var(--color-brand-border);
  color: var(--color-brand);
}

.inspector-body {
  flex: 1;
  overflow-y: auto;
  display: grid;
  align-content: start;
  gap: 14px;
  padding: 16px;
}

.entity-title {
  display: flex;
  align-items: flex-start;
  gap: 9px;
}

.entity-title h3 {
  margin: 0;
  font-size: 16px;
  line-height: 1.35;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.type-dot {
  flex: none;
  margin-block-start: 5px;
  inline-size: 10px;
  block-size: 10px;
  border-radius: 50%;
}

.type-dot.small {
  margin-block-start: 0;
  inline-size: 8px;
  block-size: 8px;
}

.meta-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.meta-pill {
  padding: 3px 10px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 600;
}

.meta-pill.is-accent {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.inspector-section {
  display: grid;
  gap: 7px;
}

.inspector-section h4 {
  margin: 0;
  font-size: 12px;
  font-weight: 700;
  color: var(--color-muted);
  letter-spacing: 0.03em;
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
}

.pivot-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.pivot-actions button {
  flex: 1 1 120px;
  min-block-size: 34px;
  padding: 6px 12px;
  border: 0;
  border-radius: var(--radius-control);
  background: var(--color-brand-gradient);
  color: #ffffff;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.pivot-actions button.secondary {
  border: 1px solid var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.neighbor-list {
  display: grid;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.neighbor-btn {
  width: 100%;
  display: grid;
  gap: 3px;
  padding: 8px 10px;
  border: 1px solid var(--color-line);
  border-radius: 10px;
  background: var(--color-surface-subtle);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}

.neighbor-btn:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
}

.neighbor-main {
  display: flex;
  align-items: center;
  gap: 7px;
}

.neighbor-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.neighbor-rel {
  font-size: 11.5px;
  color: var(--color-muted);
  overflow-wrap: anywhere;
}

.edge-endpoints {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.endpoint-chip {
  padding: 5px 11px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-control);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.edge-arrow {
  color: var(--color-muted);
  font-weight: 700;
}

@media (max-width: 960px) {
  .graph-inspector {
    max-block-size: 420px;
    border-inline-start: 0;
    border-block-start: 1px solid var(--color-line);
  }
}
</style>
