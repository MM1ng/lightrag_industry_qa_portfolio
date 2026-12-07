<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import GraphFilters from '../components/graph/GraphFilters.vue'
import NativeGraphFrame from '../components/graph/NativeGraphFrame.vue'
import { useSessionStore } from '../app/stores/session'

const session = useSessionStore()
const query = shallowRef('')
const hops = shallowRef<1 | 2>(1)
const showNodeLabels = shallowRef(true)
const showEdgeLabels = shallowRef(false)

const nativeGraphUrl = computed(() => {
  const kbId = session.activeKnowledgeBaseId
  if (!kbId) return ''
  const params = new URLSearchParams({
    limit: '50',
    hops: String(hops.value),
    show_node_labels: String(showNodeLabels.value),
    show_edge_labels: String(showEdgeLabels.value),
  })
  if (query.value) params.set('query', query.value)
  return `/v1/knowledge-bases/${encodeURIComponent(kbId)}/graph/native?${params.toString()}`
})

function loadOverview() {
  query.value = ''
  hops.value = 1
}

function search(value: string, nextHops: 1 | 2) {
  query.value = value
  hops.value = nextHops
}
</script>

<template>
  <section class="graph-view">
    <header class="graph-intro">
      <div>
        <div class="graph-kicker mono">
          <span aria-hidden="true" />
          文档工作台 <span aria-hidden="true">/</span> 知识图谱
        </div>
        <h1>产品实体与技术关系图谱</h1>
        <p>基于当前激活 Generation 的 GraphML 渲染；保留 LightRAG 原生只读交互，支持拖动、缩放与邻域检索。</p>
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
        v-if="nativeGraphUrl"
        v-model:show-node-labels="showNodeLabels"
        v-model:show-edge-labels="showEdgeLabels"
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
            <h2 id="graph-result">{{ query || '全局概览' }}</h2>
            <p>{{ query ? `实体邻域 · ${hops} 跳` : '主要实体及其关系' }}</p>
          </div>
        </div>
        <span class="graph-scope">只读视图</span>
      </div>

      <p v-if="!nativeGraphUrl" class="empty-graph">请先选择一个可用知识库，再查看它的知识图谱。</p>
      <NativeGraphFrame v-else :src="nativeGraphUrl" />
      <footer v-if="nativeGraphUrl" class="graph-hint">拖动画布平移 · 滚动或使用画布按钮缩放 · 点击节点查看关联</footer>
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

.graph-intro {
  position: relative;
  isolation: isolate;
  padding: clamp(18px, 2.2vw, 24px) clamp(20px, 2.5vw, 26px);
  margin-block-end: 18px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  background-image: var(--color-aurora);
  box-shadow: var(--shadow-panel);
  overflow: hidden;
}

.graph-kicker {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
  color: var(--color-brand);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

.graph-kicker span:first-child {
  inline-size: 7px;
  block-size: 7px;
  border-radius: 50%;
  background: var(--color-brand-gradient);
}

.graph-intro h1 {
  margin: 7px 0 5px;
  font-size: clamp(22px, 2.2vw, 28px);
  font-weight: 700;
  letter-spacing: -0.025em;
  line-height: 1.25;
  color: var(--color-ink);
}

.graph-intro p {
  margin: 0;
  max-width: 640px;
  color: var(--color-muted);
  font-size: 13.5px;
  line-height: 1.6;
}

.graph-motif {
  position: absolute;
  z-index: -1;
  inset-block: 0;
  inset-inline-end: 16px;
  inline-size: min(32%, 280px);
  block-size: 100%;
  color: var(--color-brand-border);
  opacity: 0.85;
}

.motif-nodes {
  fill: var(--color-surface);
}

.graph-workspace {
  min-inline-size: 0;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
  overflow: hidden;
}

.graph-caption {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px clamp(16px, 2.2vw, 22px);
  border-block-end: 1px solid var(--color-line);
  background: var(--color-surface);
}

.graph-result {
  display: flex;
  min-inline-size: 0;
  align-items: center;
  gap: 11px;
}

.result-icon {
  display: grid;
  flex: none;
  place-items: center;
  inline-size: 36px;
  block-size: 36px;
  border: 1px solid var(--color-brand-border);
  border-radius: 10px;
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.result-icon svg {
  inline-size: 20px;
}

.graph-result h2 {
  margin: 0;
  font-size: 15px;
  line-height: 1.3;
  color: var(--color-ink);
  overflow-wrap: anywhere;
}

.graph-result p {
  margin: 2px 0 0;
  color: var(--color-muted);
  font-size: 12px;
}

.graph-scope {
  flex: none;
  padding: 4px 11px;
  border: 1px solid var(--color-line);
  border-radius: var(--radius-pill);
  background: var(--color-surface-subtle);
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 600;
}

.empty-graph {
  display: grid;
  place-items: center;
  min-block-size: 240px;
  padding: 20px;
  margin: 0;
  text-align: center;
  color: var(--color-muted);
  font-size: 14px;
}

.graph-hint {
  padding: 10px clamp(16px, 2.2vw, 22px);
  border-block-start: 1px solid var(--color-line);
  background: var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 12px;
  line-height: 1.5;
}

@media (max-width: 720px) {
  .graph-motif {
    display: none;
  }
}
</style>
