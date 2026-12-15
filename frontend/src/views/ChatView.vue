<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, useTemplateRef, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiClientError, apiClient } from '../api/client'
import { useSessionStore, type AssistantMessage } from '../app/stores/session'
import HighFrequencyPrompts from '../components/chat/HighFrequencyPrompts.vue'
import ChatTimeline from '../components/chat/ChatTimeline.vue'
import ChatComposer from '../components/chat/ChatComposer.vue'
import EvidenceDrawer from '../components/chat/EvidenceDrawer.vue'
import { useChatAnswerStream } from '../composables/useChatAnswerStream'
import { useSpeech } from '../composables/useSpeech'
import { useVoiceRecorder, type RecordingResult } from '../composables/useVoiceRecorder'
import { useI18n } from '../i18n'
import type { RetrievalMode } from '../types/api'

const { t } = useI18n()

const session = useSessionStore()
const error = ref('')
const selectedCitationId = ref<string | null>(null)
const selectedAssistantId = ref<string | null>(null)
const voiceNotice = ref('')
const voicePrefill = ref('')
const recorder = useVoiceRecorder({ onAutoStop: (result) => { void transcribeRecording(result) } })
const speech = useSpeech((text) => apiClient.synthesizeSpeech(text))
const { pending, submitAnswer, stopAnswer } = useChatAnswerStream()
const conversationEnd = useTemplateRef<HTMLElement>('conversationEnd')
const following = ref(true)
let lastScroll = 0

// 宽屏时原文证据以可拖拽右侧分屏形式与问答并排，窄屏退回滑出抽屉
const WIDE_BREAKPOINT = 1080
const DEFAULT_EVIDENCE_WIDTH = 440
const isWideViewport = ref(typeof window !== 'undefined' && window.innerWidth >= WIDE_BREAKPOINT)
const evidenceWidth = ref(DEFAULT_EVIDENCE_WIDTH)
const resizing = ref(false)
const dockedOpen = computed(() => isWideViewport.value && Boolean(selectedCitationId.value))

function clampEvidenceWidth(value: number) {
  const max = Math.max(360, Math.min(680, window.innerWidth - 520))
  return Math.round(Math.min(max, Math.max(360, value)))
}

function updateViewport() {
  isWideViewport.value = window.innerWidth >= WIDE_BREAKPOINT
  if (isWideViewport.value) evidenceWidth.value = clampEvidenceWidth(evidenceWidth.value)
}

function onResizeMove(event: PointerEvent) {
  evidenceWidth.value = clampEvidenceWidth(window.innerWidth - event.clientX)
}

function stopResize() {
  resizing.value = false
  window.removeEventListener('pointermove', onResizeMove)
  window.removeEventListener('pointerup', stopResize)
}

function startResize(event: PointerEvent) {
  event.preventDefault()
  resizing.value = true
  window.addEventListener('pointermove', onResizeMove)
  window.addEventListener('pointerup', stopResize)
}

function resetEvidenceWidth() {
  evidenceWidth.value = clampEvidenceWidth(DEFAULT_EVIDENCE_WIDTH)
}

function nudgeEvidenceWidth(event: KeyboardEvent) {
  if (event.key === 'ArrowLeft') evidenceWidth.value = clampEvidenceWidth(evidenceWidth.value + 24)
  else if (event.key === 'ArrowRight') evidenceWidth.value = clampEvidenceWidth(evidenceWidth.value - 24)
  else return
  event.preventDefault()
}

function scrollToLatest() {
  conversationEnd.value?.scrollIntoView?.({ block: 'end', behavior: 'instant' })
  lastScroll = window.scrollY
}

function followLatest() {
  following.value = true
  scrollToLatest()
}

function trackScroll() {
  const end = conversationEnd.value
  if (end) {
    const offset = window.scrollY
    if (offset < lastScroll - 2) following.value = false
    else if (end.getBoundingClientRect().bottom <= window.innerHeight + 64) following.value = true
    lastScroll = offset
  }
}

onMounted(() => {
  window.addEventListener('scroll', trackScroll, { passive: true })
  window.addEventListener('resize', updateViewport)
})
onUnmounted(() => {
  window.removeEventListener('scroll', trackScroll)
  window.removeEventListener('resize', updateViewport)
  stopResize()
})
watch([pending, () => session.messages.length], ([, len]) => {
  if (len === 0) {
    selectedCitationId.value = null
    selectedAssistantId.value = null
    selectedSuggestedMode.value = false
  }
  if (following.value) scrollToLatest()
}, { flush: 'post' })

const isEmpty = computed(() => session.messages.length === 0)
const activeManual = computed(() => session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)?.name || t('chat.activeManualFallback'))
const activeDocCount = computed(() => {
  const kb = session.knowledgeBases.find((item) => item.id === session.activeKnowledgeBaseId)
  return kb ? (kb.active_document_count ?? kb.document_count) : 0
})
const selectedSuggestedMode = ref(false)
const selectedEvidence = computed(() => {
  const target = session.messages.find((message): message is AssistantMessage => message.role === 'assistant' && message.id === selectedAssistantId.value)
  if (!target) return []
  if (selectedSuggestedMode.value) {
    return (target.result.suggested_sources ?? []).map((item, index) => ({
      evidence_id: `SUG_${index + 1}`,
      citation_id: `suggest_${index + 1}`,
      document_name: item.document_name,
      document_id: item.document_id ?? null,
      page: item.page,
      generation_id: item.generation_id ?? null,
      excerpt: item.excerpt ?? '',
      relevance_label: t('answer.suggestedSourceBadge'),
    }))
  }
  return target.result.evidence ?? []
})
const readinessMessage = computed(() => {
  if (session.apiReachability === 'unavailable') return t('chat.readinessUnavailable')
  if (session.knowledgeBaseListState === 'loading') return t('chat.readinessLoading')
  if (session.knowledgeBaseListState === 'error') return session.knowledgeBaseError || t('chat.readinessErrorFallback')
  if (session.knowledgeBaseListState === 'empty') return session.hasAdminAccess ? t('chat.readinessEmptyAdmin') : t('chat.readinessEmptyUser')
  if (session.activeKnowledgeBaseState === 'not_ready') return t('chat.readinessNotReady')
  if (!session.activeKnowledgeBaseId) return t('chat.readinessSelectKb')
  return ''
})

function submitQuestion(question: string) {
  if (pending.value) return
  const kbId = session.activeKnowledgeBaseId
  if (!session.canQueryActiveKnowledgeBase || !kbId) {
    error.value = readinessMessage.value || t('status.kbNotReady')
    return
  }
  error.value = ''
  following.value = true
  void submitAnswer(kbId, question)
}

// 提示词只负责提交，不回填输入框：回填会在提交后留下上一轮文本。
function handlePrompt(question: string) { submitQuestion(question) }

// 拒答 / 部分回答后的引导：切换检索策略或开启深度思考后原问题重试
function retryWith(payload: { question: string; mode?: RetrievalMode; thinking?: boolean }) {
  if (payload.mode) session.retrievalMode = payload.mode
  if (payload.thinking) session.enableThinking = true
  submitQuestion(payload.question)
}

// 把原问题放回输入框供用户修改（先清空再赋值，确保重复点击也能触发回填）
async function editQuestion(question: string) {
  voicePrefill.value = ''
  await nextTick()
  voicePrefill.value = question
  await nextTick()
  document.getElementById('question')?.focus()
}

/**
 * One button toggles recording. The transcript goes into the composer for
 * review instead of being submitted: ASR mishears industrial terms and also
 * invents a short phrase when the audio is unusable.
 */
async function toggleRecording() {
  if (recorder.state.value === 'recording') {
    await transcribeRecording(await recorder.stop())
    return
  }
  voiceNotice.value = ''
  await recorder.start()
  if (recorder.state.value === 'denied') voiceNotice.value = recorder.errorMessage.value
}

async function transcribeRecording(recorded: RecordingResult | null) {
  if (!recorded) { voiceNotice.value = recorder.errorMessage.value; return }
  voiceNotice.value = t('chat.voiceRecognizing')
  try {
    const result = await apiClient.transcribeAudio(recorded.blob, recorded.durationMs)
    if (result.low_confidence || !result.text.trim()) {
      voiceNotice.value = t('chat.voiceLowConfidence')
      return
    }
    voicePrefill.value = result.text
    voiceNotice.value = ''
  } catch (cause) {
    voiceNotice.value = cause instanceof ApiClientError ? cause.message : t('error.voiceTranscribe')
  }
}

const latestAnswer = computed(() => {
  for (let index = session.messages.length - 1; index >= 0; index -= 1) {
    const message = session.messages[index]
    if (message.role === 'assistant') return (message as AssistantMessage).result.answer
  }
  return ''
})

async function toggleSpeech() {
  if (speech.state.value === 'playing') { speech.stop(); voiceNotice.value = ''; return }
  if (speech.state.value === 'synthesizing') return
  if (!latestAnswer.value) return
  await speech.speak(latestAnswer.value)
  // A truncated clip still plays: that is a notice, not a failure, and the
  // user has to be told the answer was not read whole.
  voiceNotice.value = speech.state.value === 'error'
    ? speech.errorMessage.value
    : speech.notice.value
}

function selectCitation(messageId: string, citationId: string) {
  selectedSuggestedMode.value = false
  selectedAssistantId.value = messageId
  selectedCitationId.value = citationId
}

function selectSuggestedSource(messageId: string, index: number) {
  selectedSuggestedMode.value = true
  selectedAssistantId.value = messageId
  selectedCitationId.value = `suggest_${index + 1}`
}
function handleFeedback(messageId: string, payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }) {
  const message = session.messages.find((item): item is AssistantMessage => item.id === messageId && item.role === 'assistant')
  if (!message || !message.result.request_id || message.feedbackSubmitted) return
  apiClient.submitFeedback({ request_id: message.result.request_id, feedback_type: payload.type, feedback_reason: payload.reason, feedback_comment: payload.comment })
    .then(() => session.markFeedbackSubmitted(messageId))
    .catch(() => { error.value = t('chat.feedbackError') })
}
</script>

<template>
  <section
    class="chat-view"
    :class="{ 'chat-view--split': dockedOpen, 'chat-view--resizing': resizing }"
  >
    <div class="chat-pane" :class="isEmpty ? 'chat-pane--empty' : 'chat-pane--active'">
      <div class="chat-stage">
        <!-- 空态：Linear 官网风居中 Hero -->
        <header v-if="isEmpty" class="hero-intro">
          <div class="hero-beam" aria-hidden="true" />
          <div class="hero-pill">
            <span class="hero-dot" aria-hidden="true" />
            <span>{{ t('chat.heroKbPrefix') }}</span>
            <strong>{{ activeManual }}</strong>
            <span v-if="activeDocCount" class="hero-pill-count mono">{{ t('chat.heroDocCount', { count: activeDocCount }) }}</span>
          </div>
          <h1>
            <span class="hero-lead">{{ t('chat.heroTitleLead') }}</span>
            <span class="hero-gradient">{{ t('chat.heroTitleHighlight') }}</span>
          </h1>
          <p>{{ t('chat.heroSubtitle') }}</p>
        </header>

        <!-- 就绪度告警条 -->
        <div
          v-if="readinessMessage"
          class="readiness-panel"
          :class="{ danger: session.apiReachability === 'unavailable' || session.knowledgeBaseListState === 'error' }"
        >
          <strong>{{ session.canQueryActiveKnowledgeBase ? t('chat.readinessOk') : t('chat.readinessBlocked') }}</strong>
          <p>{{ readinessMessage }}</p>
          <RouterLink v-if="session.hasAdminAccess && session.knowledgeBaseListState === 'empty'" to="/admin/knowledge-bases">
            {{ t('chat.manageKbLink') }}
          </RouterLink>
        </div>

        <!-- 对话态：无外框舒展时间线 -->
        <div v-if="!isEmpty" class="stream-flow">
          <ChatTimeline
            :messages="session.messages"
            :pending="pending"
            @select-citation="selectCitation"
            @select-suggested-source="selectSuggestedSource"
            @retry="submitQuestion"
            @feedback="handleFeedback"
            @retry-with="retryWith"
            @edit-question="editQuestion"
          />
        </div>

        <!-- 朗读工具条紧贴最新回答底部 -->
        <div v-if="latestAnswer && !pending" class="speak-row">
          <button
            type="button"
            class="speak"
            :disabled="speech.state.value === 'synthesizing'"
            :aria-label="speech.state.value === 'playing' ? t('chat.speakStop') : t('chat.speakStart')"
            @click="toggleSpeech"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
              <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" />
              <path d="M15.54 8.46a5 5 0 0 1 0 7.07" />
            </svg>
            <span>{{ speech.state.value === 'playing' ? t('chat.speakStop') : speech.state.value === 'synthesizing' ? t('chat.speakSynthesizing') : t('chat.speakStart') }}</span>
          </button>
          <span v-if="speech.state.value === 'playing'" class="speak-hint">{{ t('chat.speakHint') }}</span>
        </div>

        <!-- Keep the live region mounted. Announce transitions instead of replaying every streamed fragment. -->
        <div class="chat-announcement" role="status">
          {{ pending?.stage === 'retrieving' ? t('chat.announceRetrieving') : pending ? t('chat.announceGenerating') : isEmpty ? '' : t('chat.announceDone') }}
        </div>
      </div>

      <!-- 保持单一 ChatComposer 始终挂载，防止空态提交切换布局时销毁草稿或焦点 -->
      <div class="composer-shell" :class="{ 'composer-shell--docked': !isEmpty }">
        <div class="composer-inner" :class="{ 'composer-inner--hero': isEmpty }">
          <div v-if="isEmpty" class="hero-horizon" aria-hidden="true" />
          <button v-if="pending && !following" type="button" class="jump-to-latest" @click="followLatest">
            <span aria-hidden="true">↓</span> {{ t('chat.jumpLatest') }}
          </button>

          <ChatComposer
            :disabled="!session.canQueryActiveKnowledgeBase"
            :generating="Boolean(pending)"
            :error="error || readinessMessage"
            :prefill="voicePrefill"
            :recording="recorder.state.value === 'recording'"
            :voice-notice="voiceNotice"
            :enable-thinking="session.enableThinking"
            :retrieval-mode="session.retrievalMode"
            @submit="submitQuestion"
            @stop="stopAnswer"
            @toggle-recording="toggleRecording"
            @toggle-thinking="session.enableThinking = !session.enableThinking"
            @update:retrieval-mode="session.retrievalMode = $event"
          />

          <ul v-if="isEmpty" class="hero-features">
            <li>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6M9 14l2 2 4-4" /></svg>
              {{ t('chat.heroFeatTrace') }}
            </li>
            <li>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M12 3 4 6v6c0 4.5 3.4 8.3 8 9 4.6-.7 8-4.5 8-9V6l-8-3Z" /><path d="m9 12 2 2 4-4" /></svg>
              {{ t('chat.heroFeatGuard') }}
            </li>
            <li>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="6" cy="12" r="2.5" /><circle cx="18" cy="6" r="2.5" /><circle cx="18" cy="18" r="2.5" /><path d="M8.3 10.8 15.7 7.2M8.3 13.2l7.4 3.6" /></svg>
              {{ t('chat.heroFeatHybrid') }}
            </li>
          </ul>

          <aside v-if="isEmpty" class="empty-prompts" :aria-label="t('chat.promptsAria')">
            <div class="prompts-head">
              <span class="prompts-kicker mono">{{ t('chat.promptsKicker') }}</span>
              <h2>{{ t('chat.promptsHeading') }}</h2>
            </div>
            <HighFrequencyPrompts @submit="handlePrompt" />
          </aside>

          <p class="scope-note">
            <span>{{ t('chat.scopeNote') }}</span>
            <span v-if="isEmpty" class="hero-hint">{{ t('cmd.heroHint') }}</span>
          </p>
        </div>
      </div>

      <div ref="conversationEnd" aria-hidden="true" />
    </div>

    <div
      v-if="dockedOpen"
      class="split-resizer"
      role="separator"
      aria-orientation="vertical"
      tabindex="0"
      :aria-label="t('drawer.resizeAria')"
      :aria-valuenow="evidenceWidth"
      @pointerdown="startResize"
      @dblclick="resetEvidenceWidth"
      @keydown="nudgeEvidenceWidth"
    />

    <EvidenceDrawer
      :visible="Boolean(selectedCitationId)"
      :docked="isWideViewport"
      :docked-width="evidenceWidth"
      :evidence="selectedEvidence"
      :selected-citation-id="selectedCitationId"
      @close="selectedCitationId = null"
      @select="selectedCitationId = $event"
    />
  </section>
</template>

<style scoped>
.chat-view {
  display: flex;
  align-items: stretch;
  width: 100%;
  min-height: calc(100vh - 52px);
  min-height: calc(100dvh - 52px);
}

.chat-view--resizing {
  cursor: col-resize;
  user-select: none;
}

.chat-pane {
  position: relative;
  overflow-x: clip;
  display: flex;
  flex: 1 1 0;
  flex-direction: column;
  min-width: 0;
  background-image: var(--color-aurora);
  background-repeat: no-repeat;
}

/* 空态：精密点阵网格 + 顶部聚光 */
.chat-pane--empty {
  justify-content: center;
  padding: clamp(28px, 6vh, 64px) clamp(16px, 3vw, 28px) 32px;
  isolation: isolate;
}

.chat-pane--empty::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: -1;
  background-image: radial-gradient(circle at 1px 1px, var(--color-line-strong) 1px, transparent 0);
  background-size: 24px 24px;
  -webkit-mask-image: radial-gradient(ellipse 62% 48% at 50% 18%, #000 20%, transparent 78%);
  mask-image: radial-gradient(ellipse 62% 48% at 50% 18%, #000 20%, transparent 78%);
  opacity: 0.55;
  pointer-events: none;
}

.chat-stage {
  width: 100%;
  max-width: 820px;
  margin-inline: auto;
  min-width: 0;
}

.chat-pane--active .chat-stage {
  flex: 1 0 auto;
  padding: 28px clamp(16px, 3vw, 28px) 20px;
}

.hero-intro {
  position: relative;
  text-align: center;
  margin-bottom: 36px;
}

/* 顶部自上而下的冷光束 */
.hero-beam {
  position: absolute;
  left: 50%;
  top: calc(-1 * clamp(28px, 6vh, 64px) - 60px);
  z-index: -1;
  width: min(880px, 120vw);
  height: 520px;
  transform: translateX(-50%);
  background:
    conic-gradient(from 180deg at 50% 0%, transparent 156deg, rgba(160, 170, 255, 0.16) 176deg, rgba(255, 255, 255, 0.10) 180deg, rgba(160, 170, 255, 0.16) 184deg, transparent 204deg);
  -webkit-mask-image: linear-gradient(to bottom, #000 0%, transparent 82%);
  mask-image: linear-gradient(to bottom, #000 0%, transparent 82%);
  filter: blur(2px);
  pointer-events: none;
}

:root[data-theme='light'] .hero-beam {
  background:
    conic-gradient(from 180deg at 50% 0%, transparent 158deg, rgba(94, 106, 210, 0.10) 176deg, rgba(94, 106, 210, 0.05) 180deg, rgba(94, 106, 210, 0.10) 184deg, transparent 202deg);
}

.hero-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  padding: 4px 6px 4px 10px;
  margin-bottom: 26px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  background: color-mix(in srgb, var(--color-surface) 82%, transparent);
  backdrop-filter: blur(8px);
  box-shadow: var(--color-inner-highlight);
  font-size: 12px;
  color: var(--color-muted);
  animation: hero-in 0.6s ease-out both;
}

.hero-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--color-success);
  box-shadow: 0 0 0 3px var(--color-success-soft), 0 0 10px var(--color-success);
}

.hero-pill strong {
  color: var(--color-ink);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hero-pill-count {
  flex: none;
  padding: 1px 8px;
  border-left: 1px solid var(--color-line-strong);
  color: var(--color-subtle);
  font-size: 11px;
}

.hero-intro h1 {
  margin: 0;
  font-size: clamp(34px, 4.6vw, 62px);
  font-weight: 600;
  letter-spacing: -0.045em;
  line-height: 1.06;
  color: var(--color-ink);
  text-wrap: balance;
}

.hero-lead,
.hero-gradient {
  display: block;
  animation: hero-in 0.7s ease-out both;
}

.hero-lead {
  background: linear-gradient(180deg, var(--color-ink) 30%, color-mix(in srgb, var(--color-ink) 72%, transparent));
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}

/* Linear 金属银白渐变标题 */
.hero-gradient {
  animation-delay: 0.08s;
  background: linear-gradient(100deg, var(--color-muted) 0%, var(--color-ink) 38%, var(--color-ink) 58%, var(--color-muted) 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}

.hero-intro p {
  margin: 20px auto 0;
  max-width: 560px;
  color: var(--color-muted);
  font-size: 15px;
  line-height: 1.7;
  text-wrap: pretty;
  animation: hero-in 0.7s ease-out 0.16s both;
}

/* Composer 背后的地平线弧光 */
.composer-inner--hero {
  position: relative;
  isolation: isolate;
  animation: hero-in 0.7s ease-out 0.22s both;
}

.hero-horizon {
  position: absolute;
  left: 50%;
  top: -46px;
  z-index: -1;
  width: min(1180px, 150%);
  aspect-ratio: 3 / 1;
  transform: translateX(-50%);
  border-radius: 50%;
  border-top: 1px solid rgba(190, 196, 255, 0.34);
  background: radial-gradient(60% 50% at 50% 0%, rgba(113, 112, 255, 0.16), transparent 70%);
  box-shadow: 0 -24px 80px -28px rgba(113, 112, 255, 0.55);
  -webkit-mask-image: linear-gradient(90deg, transparent 6%, #000 32%, #000 68%, transparent 94%);
  mask-image: linear-gradient(90deg, transparent 6%, #000 32%, #000 68%, transparent 94%);
  pointer-events: none;
}

:root[data-theme='light'] .hero-horizon {
  border-top-color: rgba(94, 106, 210, 0.28);
  background: radial-gradient(60% 50% at 50% 0%, rgba(94, 106, 210, 0.08), transparent 70%);
  box-shadow: 0 -24px 80px -30px rgba(94, 106, 210, 0.32);
}

/* 流动渐变描边的主输入框 */
@property --composer-angle {
  syntax: '<angle>';
  initial-value: 0deg;
  inherits: false;
}

.composer-inner--hero :deep(.composer) {
  border: 1px solid transparent;
  background:
    linear-gradient(var(--color-surface-elevated), var(--color-surface-elevated)) padding-box,
    conic-gradient(from var(--composer-angle), var(--color-line-strong) 0deg, rgba(160, 166, 255, 0.85) 60deg, var(--color-line-strong) 120deg, var(--color-line-strong) 240deg, rgba(255, 255, 255, 0.55) 300deg, var(--color-line-strong) 360deg) border-box;
  box-shadow: var(--color-inner-highlight), 0 20px 60px -24px rgba(0, 0, 0, 0.7), 0 0 0 1px rgba(0, 0, 0, 0.2);
  animation: composer-orbit 8s linear infinite;
}

.composer-inner--hero :deep(.composer:focus-within) {
  animation-duration: 3s;
  box-shadow: var(--color-inner-highlight), 0 0 0 4px var(--color-focus), 0 20px 60px -24px rgba(0, 0, 0, 0.7);
}

:root[data-theme='light'] .composer-inner--hero :deep(.composer) {
  background:
    linear-gradient(var(--color-surface-elevated), var(--color-surface-elevated)) padding-box,
    conic-gradient(from var(--composer-angle), var(--color-line-strong) 0deg, rgba(94, 106, 210, 0.7) 60deg, var(--color-line-strong) 120deg, var(--color-line-strong) 360deg) border-box;
  box-shadow: 0 1px 2px rgba(15, 16, 18, 0.04), 0 20px 50px -24px rgba(15, 16, 18, 0.18);
}

@keyframes composer-orbit {
  to { --composer-angle: 360deg; }
}

/* 能力标签条 */
.hero-features {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px 22px;
  margin: 18px 0 0;
  padding: 0;
  list-style: none;
  color: var(--color-muted);
  font-size: 12px;
}

.hero-features li {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}

.hero-features svg {
  width: 14px;
  height: 14px;
  color: var(--color-subtle);
}

@keyframes hero-in {
  from {
    opacity: 0;
    transform: translateY(8px);
    filter: blur(4px);
  }
}

/* 服务与知识库就绪度告警条 */
.readiness-panel {
  margin: 0 auto 18px;
  padding: 11px 14px;
  border: 1px solid var(--color-amber-border);
  border-radius: var(--radius-panel);
  background: var(--color-amber-soft);
  font-size: 13px;
  line-height: 1.6;
}

.readiness-panel strong {
  display: block;
  color: var(--color-amber);
  font-weight: 600;
}

.readiness-panel.danger {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
}

.readiness-panel.danger strong {
  color: var(--color-danger);
}

.readiness-panel p {
  margin: 3px 0 0;
  color: var(--color-ink-secondary);
}

.readiness-panel a {
  display: inline-flex;
  margin-top: 8px;
  color: var(--color-brand);
  font-weight: 500;
  text-decoration: none;
}

.readiness-panel a:hover {
  text-decoration: underline;
}

.stream-flow {
  min-width: 0;
}

.speak-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 10px 0 0;
  padding-inline-start: 40px;
}

.speak {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 500;
  transition: border-color 0.12s ease, color 0.12s ease;
}

.speak:enabled:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.speak:disabled {
  cursor: wait;
  opacity: 0.6;
}

.speak svg {
  width: 13px;
  height: 13px;
}

.speak-hint {
  color: var(--color-brand);
  font-size: 12px;
}

.composer-shell {
  width: 100%;
  min-width: 0;
}

.composer-inner {
  width: 100%;
  max-width: 820px;
  margin-inline: auto;
}

.composer-shell--docked {
  position: sticky;
  bottom: 0;
  z-index: 8;
  margin-top: auto;
  padding: 18px clamp(16px, 3vw, 28px) 12px;
  background: var(--color-dock-fade);
}

.jump-to-latest {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 28px;
  margin: 0 auto 10px;
  padding: 0 12px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface-elevated);
  box-shadow: var(--shadow-floating);
  font-size: 12px;
  font-weight: 500;
}

.jump-to-latest:hover {
  color: var(--color-ink);
  border-color: var(--color-line-hover);
}

.empty-prompts {
  margin-top: 40px;
}

.prompts-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
  padding-inline: 2px;
}

.prompts-kicker {
  color: var(--color-subtle);
  font-size: 10px;
  font-weight: 500;
  letter-spacing: 0.1em;
}

.prompts-head h2 {
  margin: 0;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--color-muted);
}

.scope-note {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 4px 14px;
  margin: 14px 0 0;
  color: var(--color-subtle);
  font-size: 11.5px;
  text-align: center;
}

.hero-hint {
  color: var(--color-muted);
}

/* 可拖拽分屏分隔线 */
.split-resizer {
  position: relative;
  flex: none;
  width: 5px;
  margin-inline: -2px;
  z-index: 9;
  cursor: col-resize;
  outline: none;
}

.split-resizer::after {
  content: '';
  position: sticky;
  top: 52px;
  display: block;
  width: 1px;
  height: calc(100vh - 52px);
  margin-inline: auto;
  background: transparent;
  transition: background-color 0.12s ease, width 0.12s ease;
}

.split-resizer:hover::after,
.split-resizer:focus-visible::after,
.chat-view--resizing .split-resizer::after {
  width: 2px;
  background: var(--color-brand);
}

.chat-announcement {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

@media (max-width: 640px) {
  .chat-pane--empty {
    justify-content: flex-start;
    padding: 22px 14px 28px;
  }

  .hero-intro {
    margin-bottom: 20px;
  }

  .hero-intro h1 {
    font-size: 27px;
  }

  .speak-row {
    padding-inline-start: 0;
  }

  .composer-shell--docked {
    padding: 14px 12px 10px;
  }
}
</style>
