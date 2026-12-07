<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { translateGraphType, useI18n } from '../../i18n'
import type { GraphExploreEdge, GraphExploreNode } from '../../types/api'

const { t } = useI18n()

const props = defineProps<{
  nodes: GraphExploreNode[]
  edges: GraphExploreEdge[]
  mode: '2d' | '3d'
  selectedNodeId: string | null
  selectedEdgeId: string | null
  centerNodeId: string | null
  showNodeLabels: boolean
  showEdgeLabels: boolean
}>()

const emit = defineEmits<{
  'select-node': [id: string]
  'select-edge': [id: string]
  'clear-selection': []
  'pivot-node': [label: string]
}>()

type GraphNodeDatum = GraphExploreNode & {
  x?: number
  y?: number
  z?: number
  vx?: number
  vy?: number
  vz?: number
}

type GraphEdgeDatum = Omit<GraphExploreEdge, 'source' | 'target'> & {
  source: string | GraphNodeDatum
  target: string | GraphNodeDatum
}

interface Force2DController {
  graphData: (data: { nodes: GraphNodeDatum[]; links: GraphEdgeDatum[] }) => Force2DController
  width: (v: number) => Force2DController
  height: (v: number) => Force2DController
  backgroundColor: (v: string) => Force2DController
  zoom: (() => number) & ((scale: number, ms?: number) => Force2DController)
  centerAt: (x?: number, y?: number, ms?: number) => Force2DController
  zoomToFit: (ms?: number, pad?: number) => Force2DController
  d3ReheatSimulation: () => Force2DController
  _destructor: () => void
  [key: string]: unknown
}

interface Force3DController {
  graphData: (data: { nodes: GraphNodeDatum[]; links: GraphEdgeDatum[] }) => Force3DController
  width: (v: number) => Force3DController
  height: (v: number) => Force3DController
  backgroundColor: (v: string) => Force3DController
  cameraPosition: (pos?: { x?: number; y?: number; z?: number }, lookAt?: { x: number; y: number; z: number }, ms?: number) => Force3DController
  zoomToFit: (ms?: number, pad?: number) => Force3DController
  d3ReheatSimulation: () => Force3DController
  _destructor: () => void
  [key: string]: unknown
}

const stageRef = ref<HTMLElement | null>(null)
const viewportRef = ref<HTMLElement | null>(null)
const hoveredNodeId = shallowRef<string | null>(null)
const hoveredEdgeId = shallowRef<string | null>(null)
const isDarkTheme = shallowRef(false)
const isFullscreen = shallowRef(false)
const engineLoading = shallowRef(false)
const engineError = shallowRef('')
const supportsCanvas = shallowRef(true)

let graph2D: Force2DController | null = null
let graph3D: Force3DController | null = null
let resizeObserver: ResizeObserver | null = null
let themeObserver: MutationObserver | null = null
let lastClickNodeId = ''
let lastClickTs = 0
let nodeSnapshot: GraphNodeDatum[] = []
let edgeSnapshot: GraphEdgeDatum[] = []

function endpointId(endpoint: string | GraphNodeDatum): string {
  return typeof endpoint === 'string' ? endpoint : String(endpoint.id)
}

const activeNodeId = computed(() => hoveredNodeId.value || props.selectedNodeId)
const isLargeGraph = computed(() => props.nodes.length > 300 || props.edges.length > 500)

const neighborSets = computed(() => {
  const adj = new Map<string, Set<string>>()
  for (const edge of props.edges) {
    if (!adj.has(edge.source)) adj.set(edge.source, new Set())
    if (!adj.has(edge.target)) adj.set(edge.target, new Set())
    adj.get(edge.source)!.add(edge.target)
    adj.get(edge.target)!.add(edge.source)
  }
  return adj
})

const highlightedNodeIds = computed(() => {
  const focus = activeNodeId.value
  if (!focus) return null
  const set = new Set<string>([focus])
  const neighbors = neighborSets.value.get(focus)
  if (neighbors) {
    for (const n of neighbors) set.add(n)
  }
  return set
})

const topDegreeThreshold = computed(() => {
  if (props.nodes.length <= 10) return 0
  const sorted = [...props.nodes].map((n) => n.degree).sort((a, b) => b - a)
  return sorted[Math.min(9, sorted.length - 1)] ?? 0
})

function syncThemeFlag() {
  isDarkTheme.value = typeof document !== 'undefined'
    && document.documentElement.getAttribute('data-theme') === 'dark'
}

function nodeRadius(degree: number): number {
  const d = Math.max(0, degree)
  return isLargeGraph.value ? 3 + Math.log1p(d) * 1.65 : 4.5 + Math.log1p(d) * 2.4
}

function sync2DPerformance(instance: Force2DController) {
  const large = isLargeGraph.value
  ;(instance as any)
    .linkDirectionalArrowLength(large ? 0 : 4.2)
    .cooldownTicks(large ? 75 : 110)
  ;(instance as any).d3Force('charge')?.strength?.(large ? -55 : -180)
  ;(instance as any).d3Force('link')?.distance?.(large ? 34 : 58)
}

function sync3DPerformance(instance: Force3DController) {
  const large = isLargeGraph.value
  ;(instance as any)
    .nodeResolution(large ? 6 : 12)
    .cooldownTicks(large ? 75 : 110)
}

function hexToRgba(hex: string, alpha: number): string {
  const clean = hex.replace('#', '')
  if (!/^[0-9a-f]{6}$/i.test(clean)) {
    return `rgba(110, 41, 246, ${alpha})`
  }
  const r = Number.parseInt(clean.slice(0, 2), 16)
  const g = Number.parseInt(clean.slice(2, 4), 16)
  const b = Number.parseInt(clean.slice(4, 6), 16)
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

function buildGraphData(): { nodes: GraphNodeDatum[]; links: GraphEdgeDatum[] } {
  const nodes: GraphNodeDatum[] = props.nodes.map((node) => ({
    ...node,
    x: node.x,
    y: node.y,
  }))
  const links: GraphEdgeDatum[] = props.edges.map((edge) => ({
    ...edge,
    source: edge.source,
    target: edge.target,
  }))
  nodeSnapshot = nodes
  edgeSnapshot = links
  return { nodes, links }
}

function isLinkHighlighted(link: GraphEdgeDatum): boolean {
  if (props.selectedEdgeId && link.id === props.selectedEdgeId) return true
  if (hoveredEdgeId.value && link.id === hoveredEdgeId.value) return true
  const focus = activeNodeId.value
  if (!focus) return false
  return endpointId(link.source) === focus || endpointId(link.target) === focus
}

function isNodeHighlighted(nodeId: string): boolean {
  const set = highlightedNodeIds.value
  if (!set) return true
  return set.has(nodeId)
}

function formatNodeTooltip(node: GraphNodeDatum): string {
  const desc = node.description ? `<div style="margin-top:4px;opacity:0.85;max-width:280px;white-space:normal;">${escapeHtml(node.description)}</div>` : ''
  return `<div style="padding:6px 8px;font-size:12px;line-height:1.45;">
    <div style="font-weight:700;">${escapeHtml(node.label)}</div>
    <div style="opacity:0.75;">${escapeHtml(t('graph.tooltipType'))}：${escapeHtml(translateGraphType(node.type))} · ${escapeHtml(t('graph.tooltipDegree'))}：${node.degree}</div>
    ${desc}
  </div>`
}

function formatEdgeTooltip(edge: GraphEdgeDatum): string {
  const src = endpointId(edge.source)
  const tgt = endpointId(edge.target)
  const desc = edge.description ? `<div style="margin-top:4px;opacity:0.85;max-width:280px;white-space:normal;">${escapeHtml(edge.description)}</div>` : ''
  return `<div style="padding:6px 8px;font-size:12px;line-height:1.45;">
    <div style="font-weight:700;">${escapeHtml(src)} → ${escapeHtml(tgt)}</div>
    <div style="opacity:0.8;">${escapeHtml(t('graph.tooltipRelation'))}：${escapeHtml(edge.label)} · ${escapeHtml(t('graph.tooltipWeight'))}：${edge.weight}</div>
    ${desc}
  </div>`
}

function escapeHtml(text: string): string {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
}

function destroyEngines() {
  if (graph2D) {
    try {
      graph2D._destructor()
    } catch {
      // Ignore cleanup errors from detached canvas
    }
    graph2D = null
  }
  if (graph3D) {
    try {
      graph3D._destructor()
    } catch {
      // Ignore cleanup errors from WebGL context
    }
    graph3D = null
  }
  if (viewportRef.value) {
    viewportRef.value.innerHTML = ''
  }
}

function measureViewport(): { width: number; height: number } {
  const el = stageRef.value
  if (!el) return { width: 800, height: 520 }
  return {
    width: Math.max(320, el.clientWidth || 800),
    height: Math.max(380, el.clientHeight || 520),
  }
}

async function mount2DEngine() {
  const el = viewportRef.value
  if (!el || !supportsCanvas.value) return
  engineLoading.value = true
  engineError.value = ''
  try {
    const mod = await import('force-graph')
    if (!viewportRef.value || props.mode !== '2d') return
    const ForceGraphCtor = mod.default as unknown as new (element: HTMLElement) => Force2DController
    const { width, height } = measureViewport()
    const bg = isDarkTheme.value ? '#0D0E17' : '#FAFAFC'
    const instance = new ForceGraphCtor(el)
    ;(instance as any)
      .width(width)
      .height(height)
      .backgroundColor(bg)
      .nodeId('id')
      .linkSource('source')
      .linkTarget('target')
      .nodeRelSize(1)
      .nodeVal((n: GraphNodeDatum) => Math.max(1, nodeRadius(n.degree)))
      .nodeColor((n: GraphNodeDatum) => {
        const base = n.color || '#6E29F6'
        return isNodeHighlighted(n.id) ? base : hexToRgba(base, isDarkTheme.value ? 0.18 : 0.22)
      })
      .nodeLabel((n: GraphNodeDatum) => formatNodeTooltip(n))
      .nodeCanvasObjectMode(() => 'after')
      .nodeCanvasObject((node: GraphNodeDatum, ctx: CanvasRenderingContext2D, globalScale: number) => {
        const isSelected = node.id === props.selectedNodeId
        const isCenter = node.id === props.centerNodeId
        const isFocused = node.id === activeNodeId.value
        const r = nodeRadius(node.degree)
        const x = node.x ?? 0
        const y = node.y ?? 0

        if (isSelected || isCenter || isFocused) {
          ctx.save()
          ctx.beginPath()
          ctx.arc(x, y, r + 3 / Math.sqrt(Math.max(0.5, globalScale)), 0, 2 * Math.PI, false)
          ctx.lineWidth = 2 / Math.max(0.6, globalScale)
          ctx.strokeStyle = isSelected ? '#F59E0B' : '#6E29F6'
          ctx.stroke()
          ctx.restore()
        }

        const highlightedSet = highlightedNodeIds.value
        const shouldDrawLabel =
          props.showNodeLabels
          && (
            highlightedSet
              ? highlightedSet.has(node.id)
              : (isCenter || node.degree >= topDegreeThreshold.value || globalScale >= 2.6)
          )
        if (!shouldDrawLabel) return

        const safeScale = Math.max(0.5, globalScale)
        const fontSize = Math.max(3.2, Math.min(13, 11 / safeScale))
        ctx.save()
        ctx.font = `${isSelected || isCenter ? 600 : 500} ${fontSize}px Inter, "PingFang SC", sans-serif`
        const text = node.label.length > 24 ? `${node.label.slice(0, 23)}…` : node.label
        const textWidth = ctx.measureText(text).width
        const padX = 3.5 / safeScale
        const padY = 1.5 / safeScale
        const boxH = fontSize + 3 / safeScale
        const boxY = y + r + 2.5 / safeScale
        const boxX = x - textWidth / 2 - padX
        const boxW = textWidth + padX * 2
        const radius = 3 / safeScale

        ctx.beginPath()
        if (typeof ctx.roundRect === 'function') {
          ctx.roundRect(boxX, boxY, boxW, boxH, radius)
        } else {
          ctx.rect(boxX, boxY, boxW, boxH)
        }
        ctx.fillStyle = isDarkTheme.value ? 'rgba(17, 18, 27, 0.84)' : 'rgba(255, 255, 255, 0.90)'
        ctx.fill()
        ctx.lineWidth = 0.7 / safeScale
        ctx.strokeStyle = isDarkTheme.value ? 'rgba(255, 255, 255, 0.14)' : 'rgba(15, 23, 42, 0.10)'
        ctx.stroke()
        ctx.textAlign = 'center'
        ctx.textBaseline = 'top'
        ctx.fillStyle = isDarkTheme.value ? '#F4F4F8' : '#18181B'
        ctx.fillText(text, x, boxY + padY)
        ctx.restore()
      })
      .linkLabel((l: GraphEdgeDatum) => formatEdgeTooltip(l))
      .linkColor((l: GraphEdgeDatum) => {
        if (isLinkHighlighted(l)) return isDarkTheme.value ? '#A78BFA' : '#6E29F6'
        if (activeNodeId.value || props.selectedEdgeId) {
          return isDarkTheme.value ? 'rgba(148, 163, 184, 0.12)' : 'rgba(100, 116, 139, 0.14)'
        }
        return isDarkTheme.value ? 'rgba(148, 163, 184, 0.36)' : 'rgba(100, 116, 139, 0.34)'
      })
      .linkWidth((l: GraphEdgeDatum) => (isLinkHighlighted(l) ? 2.4 : Math.min(2.2, 0.9 + (l.weight - 1) * 0.35)))
      .linkDirectionalArrowLength(4.2)
      .linkDirectionalArrowRelPos(0.95)
      .linkDirectionalParticles((l: GraphEdgeDatum) => (isLinkHighlighted(l) ? 3 : 0))
      .linkDirectionalParticleWidth(2.6)
      .linkDirectionalParticleSpeed(0.006)
      .linkCanvasObjectMode(() => (props.showEdgeLabels ? 'after' : undefined))
      .linkCanvasObject((link: GraphEdgeDatum, ctx: CanvasRenderingContext2D, globalScale: number) => {
        if (!props.showEdgeLabels || !link.label) return
        if (globalScale < 0.9 && !isLinkHighlighted(link)) return
        const s = typeof link.source === 'object' ? link.source : null
        const t = typeof link.target === 'object' ? link.target : null
        if (!s || !t || s.x === undefined || s.y === undefined || t.x === undefined || t.y === undefined) return
        const midX = (s.x + t.x) / 2
        const midY = (s.y + t.y) / 2
        const fontSize = Math.max(8, 10 / Math.sqrt(Math.max(0.6, globalScale)))
        const label = link.label.length > 20 ? `${link.label.slice(0, 19)}…` : link.label
        ctx.save()
        ctx.font = `500 ${fontSize}px Inter, sans-serif`
        ctx.textAlign = 'center'
        ctx.textBaseline = 'middle'
        ctx.fillStyle = isDarkTheme.value ? 'rgba(196, 198, 214, 0.85)' : 'rgba(63, 63, 70, 0.82)'
        ctx.fillText(label, midX, midY)
        ctx.restore()
      })
      .cooldownTicks(110)
      .d3AlphaDecay(0.03)
      .d3VelocityDecay(0.32)
      .onNodeHover((node: GraphNodeDatum | null) => {
        hoveredNodeId.value = node ? String(node.id) : null
      })
      .onLinkHover((link: GraphEdgeDatum | null) => {
        hoveredEdgeId.value = link ? String(link.id) : null
      })
      .onNodeClick((node: GraphNodeDatum) => {
        const now = Date.now()
        const id = String(node.id)
        if (lastClickNodeId === id && now - lastClickTs < 360) {
          emit('pivot-node', node.label)
        } else {
          emit('select-node', id)
        }
        lastClickNodeId = id
        lastClickTs = now
      })
      .onLinkClick((link: GraphEdgeDatum) => {
        emit('select-edge', String(link.id))
      })
      .onBackgroundClick(() => {
        emit('clear-selection')
      })

    sync2DPerformance(instance)
    graph2D = instance
    instance.graphData(buildGraphData())
    setTimeout(() => {
      graph2D?.zoomToFit(450, 48)
    }, 220)
  } catch {
    engineError.value = t('graph.engine2dError')
  } finally {
    engineLoading.value = false
  }
}

async function mount3DEngine() {
  const el = viewportRef.value
  if (!el || !supportsCanvas.value) return
  engineLoading.value = true
  engineError.value = ''
  try {
    const mod = await import('3d-force-graph')
    if (!viewportRef.value || props.mode !== '3d') return
    const ForceGraph3DCtor = mod.default as unknown as new (
      element: HTMLElement,
      opts?: { rendererConfig?: Record<string, unknown> },
    ) => Force3DController
    const { width, height } = measureViewport()
    const bg = isDarkTheme.value ? '#09090F' : '#111322'
    const instance = new ForceGraph3DCtor(el, {
      rendererConfig: { antialias: true, alpha: false },
    })
    ;(instance as any)
      .width(width)
      .height(height)
      .backgroundColor(bg)
      .showNavInfo(false)
      .nodeId('id')
      .linkSource('source')
      .linkTarget('target')
      .nodeVal((n: GraphNodeDatum) =>
        isLargeGraph.value
          ? Math.max(1, Math.log1p(Math.max(0, n.degree)) * 2 + 1)
          : Math.max(1.5, Math.log1p(Math.max(0, n.degree)) * 3 + 1.5),
      )
      .nodeColor((n: GraphNodeDatum) => {
        if (n.id === props.selectedNodeId) return '#F59E0B'
        const base = n.color || '#8B5CF6'
        return isNodeHighlighted(n.id) ? base : hexToRgba(base, 0.25)
      })
      .nodeOpacity(0.94)
      .nodeLabel((n: GraphNodeDatum) => formatNodeTooltip(n))
      .linkLabel((l: GraphEdgeDatum) => formatEdgeTooltip(l))
      .linkColor((l: GraphEdgeDatum) => (isLinkHighlighted(l) ? '#A78BFA' : 'rgba(148, 163, 184, 0.42)'))
      .linkWidth((l: GraphEdgeDatum) => (isLinkHighlighted(l) ? 2.2 : isLargeGraph.value ? 0 : 0.9))
      .linkDirectionalParticles((l: GraphEdgeDatum) => (isLinkHighlighted(l) ? 3 : 0))
      .linkDirectionalParticleWidth(2.2)
      .onNodeHover((node: GraphNodeDatum | null) => {
        hoveredNodeId.value = node ? String(node.id) : null
      })
      .onLinkHover((link: GraphEdgeDatum | null) => {
        hoveredEdgeId.value = link ? String(link.id) : null
      })
      .onNodeClick((node: GraphNodeDatum) => {
        const id = String(node.id)
        const now = Date.now()
        if (lastClickNodeId === id && now - lastClickTs < 360) {
          emit('pivot-node', node.label)
        } else {
          emit('select-node', id)
          focusNode3D(node)
        }
        lastClickNodeId = id
        lastClickTs = now
      })
      .onLinkClick((link: GraphEdgeDatum) => {
        emit('select-edge', String(link.id))
      })
      .onBackgroundClick(() => {
        emit('clear-selection')
      })

    sync3DPerformance(instance)
    graph3D = instance
    instance.graphData(buildGraphData())
    setTimeout(() => {
      graph3D?.zoomToFit(600, 60)
    }, 320)
  } catch {
    engineError.value = t('graph.engine3dError')
  } finally {
    engineLoading.value = false
  }
}

function focusNode2D(node: GraphNodeDatum) {
  if (!graph2D || node.x === undefined || node.y === undefined) return
  graph2D.centerAt(node.x, node.y, 420)
  const currentZoom = graph2D.zoom()
  if (currentZoom < 1.6) {
    graph2D.zoom(1.8, 420)
  }
}

function focusNode3D(node: GraphNodeDatum) {
  if (!graph3D || node.x === undefined || node.y === undefined || node.z === undefined) return
  const dist = Math.hypot(node.x, node.y, node.z)
  const ratio = 1 + 110 / Math.max(1, dist)
  graph3D.cameraPosition(
    { x: node.x * ratio, y: node.y * ratio, z: node.z * ratio },
    { x: node.x, y: node.y, z: node.z },
    650,
  )
}

function zoomIn() {
  if (props.mode === '2d' && graph2D) {
    graph2D.zoom(Math.min(8, graph2D.zoom() * 1.35), 240)
  } else if (props.mode === '3d' && graph3D) {
    graph3D.zoomToFit(350, 20)
  }
}

function zoomOut() {
  if (props.mode === '2d' && graph2D) {
    graph2D.zoom(Math.max(0.25, graph2D.zoom() / 1.35), 240)
  } else if (props.mode === '3d' && graph3D) {
    graph3D.zoomToFit(350, 120)
  }
}

function fitToView() {
  if (props.mode === '2d' && graph2D) graph2D.zoomToFit(450, 48)
  if (props.mode === '3d' && graph3D) graph3D.zoomToFit(550, 60)
}

function resetLayout() {
  if (props.mode === '2d' && graph2D) {
    graph2D.graphData(buildGraphData()).d3ReheatSimulation()
    setTimeout(() => graph2D?.zoomToFit(420, 48), 260)
  } else if (props.mode === '3d' && graph3D) {
    graph3D.graphData(buildGraphData()).d3ReheatSimulation()
    setTimeout(() => graph3D?.zoomToFit(520, 60), 320)
  }
}

async function toggleFullscreen() {
  const el = stageRef.value
  if (!el || typeof document === 'undefined') return
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen()
    } else if (el.requestFullscreen) {
      await el.requestFullscreen()
    }
  } catch {
    // Fullscreen rejected by browser policy
  }
}

function syncFullscreenState() {
  isFullscreen.value = typeof document !== 'undefined' && document.fullscreenElement === stageRef.value
  resizeGraphToContainer()
}

function resizeGraphToContainer() {
  const { width, height } = measureViewport()
  if (graph2D) graph2D.width(width).height(height)
  if (graph3D) graph3D.width(width).height(height)
}

function detectCanvasSupport(): boolean {
  if (typeof document === 'undefined') return false
  if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent)) return false
  try {
    const testCanvas = document.createElement('canvas')
    return Boolean(testCanvas.getContext?.('2d'))
  } catch {
    return false
  }
}

async function rebuildEngine() {
  destroyEngines()
  await nextTick()
  if (!supportsCanvas.value) return
  if (props.mode === '3d') {
    await mount3DEngine()
  } else {
    await mount2DEngine()
  }
}

watch(
  () => props.mode,
  () => {
    void rebuildEngine()
  },
)

watch(
  () => [props.nodes, props.edges] as const,
  () => {
    if (!supportsCanvas.value) return
    const nextData = buildGraphData()
    if (props.mode === '2d' && graph2D) {
      sync2DPerformance(graph2D)
      graph2D.graphData(nextData)
      setTimeout(() => graph2D?.zoomToFit(400, 48), 200)
    } else if (props.mode === '3d' && graph3D) {
      sync3DPerformance(graph3D)
      graph3D.graphData(nextData)
      setTimeout(() => graph3D?.zoomToFit(500, 60), 260)
    } else {
      void rebuildEngine()
    }
  },
)

watch(
  () => props.selectedNodeId,
  (nodeId) => {
    if (!nodeId) return
    const found = nodeSnapshot.find((n) => n.id === nodeId)
    if (!found) return
    if (props.mode === '2d') focusNode2D(found)
    if (props.mode === '3d') focusNode3D(found)
  },
)

watch(isDarkTheme, (dark) => {
  if (graph2D) graph2D.backgroundColor(dark ? '#0D0E17' : '#FAFAFC')
  if (graph3D) graph3D.backgroundColor(dark ? '#09090F' : '#111322')
})

onMounted(() => {
  syncThemeFlag()
  supportsCanvas.value = detectCanvasSupport()

  if (typeof ResizeObserver !== 'undefined' && stageRef.value) {
    resizeObserver = new ResizeObserver(() => {
      resizeGraphToContainer()
    })
    resizeObserver.observe(stageRef.value)
  }

  if (typeof MutationObserver !== 'undefined' && typeof document !== 'undefined') {
    themeObserver = new MutationObserver(() => syncThemeFlag())
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme'],
    })
  }

  if (typeof document !== 'undefined') {
    document.addEventListener('fullscreenchange', syncFullscreenState)
  }

  void rebuildEngine()
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  themeObserver?.disconnect()
  if (typeof document !== 'undefined') {
    document.removeEventListener('fullscreenchange', syncFullscreenState)
  }
  destroyEngines()
  void edgeSnapshot
})
</script>

<template>
  <div ref="stageRef" class="graph-canvas-stage" :class="[`is-${mode}`, { 'is-fullscreen': isFullscreen }]">
    <div ref="viewportRef" class="canvas-viewport" :aria-label="t('graph.canvasAria')" />

    <div v-if="!supportsCanvas" class="canvas-fallback" role="region" :aria-label="t('graph.fallbackSummaryAria')">
      <p>{{ t('graph.fallbackSummary', { nodes: nodes.length, edges: edges.length, mode: mode.toUpperCase() }) }}</p>
      <ul class="fallback-node-list">
        <li v-for="node in nodes.slice(0, 12)" :key="node.id">
          <button type="button" @click="emit('select-node', node.id)">
            {{ node.label }}
          </button>
        </li>
      </ul>
    </div>

    <div v-if="engineLoading" class="canvas-overlay" role="status">
      {{ t('graph.engineInitializing', { mode: mode === '3d' ? '3D WebGL' : '2D' }) }}
    </div>

    <div v-else-if="engineError" class="canvas-overlay is-error" role="alert">
      <p>{{ engineError }}</p>
      <button type="button" @click="rebuildEngine">{{ t('topbar.retry') }}</button>
    </div>

    <div v-if="supportsCanvas && !engineError" class="canvas-toolbar" role="toolbar" :aria-label="t('graph.toolbarAria')">
      <button type="button" :title="t('graph.zoomIn')" :aria-label="t('graph.zoomIn')" @click="zoomIn">+</button>
      <button type="button" :title="t('graph.zoomOut')" :aria-label="t('graph.zoomOut')" @click="zoomOut">−</button>
      <button type="button" :title="t('graph.fitTitle')" @click="fitToView">{{ t('graph.fitView') }}</button>
      <button type="button" :title="t('graph.resetTitle')" @click="resetLayout">{{ t('graph.resetLayout') }}</button>
      <button type="button" :title="isFullscreen ? t('graph.exitFullscreen') : t('graph.fullscreenTitle')" @click="toggleFullscreen">
        {{ isFullscreen ? t('graph.exitFullscreen') : t('graph.fullscreen') }}
      </button>
    </div>

    <div v-if="mode === '3d' && supportsCanvas && !engineError" class="mode-badge mono">
      {{ t('graph.badge3d') }}
    </div>
  </div>
</template>

<style scoped>
.graph-canvas-stage {
  position: relative;
  min-inline-size: 0;
  block-size: clamp(440px, 60vh, 720px);
  block-size: clamp(440px, 60dvh, 720px);
  overflow: hidden;
  background:
    radial-gradient(circle, var(--color-brand-border) 1px, transparent 1.2px) 0 0 / 22px 22px,
    var(--color-canvas);
}

.graph-canvas-stage.is-3d {
  background: #111322;
}

.graph-canvas-stage.is-fullscreen {
  inline-size: 100vw;
  block-size: 100vh;
}

.canvas-viewport {
  inline-size: 100%;
  block-size: 100%;
}

.canvas-fallback {
  position: absolute;
  inset: 0;
  display: grid;
  align-content: center;
  justify-items: center;
  gap: 12px;
  padding: 24px;
  text-align: center;
  color: var(--color-muted);
}

.fallback-node-list {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.fallback-node-list button {
  padding: 5px 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 12px;
}

.canvas-overlay {
  position: absolute;
  inset: 0;
  display: grid;
  place-content: center;
  justify-items: center;
  gap: 10px;
  padding: 20px;
  background: rgba(15, 23, 42, 0.42);
  backdrop-filter: blur(6px);
  color: #ffffff;
  font-size: 13.5px;
  text-align: center;
}

.canvas-overlay.is-error button {
  padding: 6px 16px;
  border: 0;
  border-radius: var(--radius-pill);
  background: var(--color-brand-gradient);
  color: #ffffff;
  font-weight: 600;
}

.canvas-toolbar {
  position: absolute;
  inset-block-end: 14px;
  inset-inline-end: 14px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-glass);
  backdrop-filter: blur(12px);
  box-shadow: var(--shadow-floating);
}

.canvas-toolbar button {
  min-inline-size: 32px;
  min-block-size: 30px;
  padding: 0 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--color-ink);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.canvas-toolbar button:hover {
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.mode-badge {
  position: absolute;
  inset-block-start: 12px;
  inset-inline-start: 14px;
  padding: 4px 10px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: var(--radius-pill);
  background: rgba(9, 9, 15, 0.65);
  color: rgba(244, 244, 248, 0.88);
  font-size: 11px;
  pointer-events: none;
}
</style>
