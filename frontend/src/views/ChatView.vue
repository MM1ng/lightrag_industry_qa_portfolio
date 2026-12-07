<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useTemplateRef, watch } from 'vue'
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

onMounted(() => window.addEventListener('scroll', trackScroll, { passive: true }))
onUnmounted(() => window.removeEventListener('scroll', trackScroll))
watch([pending, () => session.messages.length], () => {
  if (following.value) scrollToLatest()
}, { flush: 'post' })

const isEmpty = computed(() => session.messages.length === 0)
const activeManual = computed(() => session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)?.name || '尚未选择知识库')
const selectedEvidence = computed(() => session.messages.find((message): message is AssistantMessage => message.role === 'assistant' && message.id === selectedAssistantId.value)?.result.evidence ?? [])
const readinessMessage = computed(() => {
  if (session.apiReachability === 'unavailable') return 'FastAPI 服务暂不可用。请确认服务已启动，然后重试。'
  if (session.knowledgeBaseListState === 'loading') return '正在读取知识库列表。'
  if (session.knowledgeBaseListState === 'error') return session.knowledgeBaseError || '知识库列表暂不可用。'
  if (session.knowledgeBaseListState === 'empty') return session.hasAdminAccess ? '当前没有可用知识库。请进入知识库管理上传文档。' : '当前没有可用知识库，请联系管理员上传技术文档。'
  if (session.activeKnowledgeBaseState === 'not_ready') return '当前知识库尚未完成索引，暂时不能提问。'
  if (!session.activeKnowledgeBaseId) return '请先选择一个可用知识库。'
  return ''
})

function submitQuestion(question: string) {
  if (pending.value) return
  const kbId = session.activeKnowledgeBaseId
  if (!session.canQueryActiveKnowledgeBase || !kbId) {
    error.value = readinessMessage.value || '当前知识库尚未就绪。'
    return
  }
  error.value = ''
  following.value = true
  void submitAnswer(kbId, question)
}

// 提示词只负责提交，不回填输入框：回填会在提交后留下上一轮文本。
function handlePrompt(question: string) { submitQuestion(question) }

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
  voiceNotice.value = '正在识别…'
  try {
    const result = await apiClient.transcribeAudio(recorded.blob, recorded.durationMs)
    if (result.low_confidence || !result.text.trim()) {
      voiceNotice.value = '未识别清楚，请重新录音。'
      return
    }
    voicePrefill.value = result.text
    voiceNotice.value = ''
  } catch (cause) {
    voiceNotice.value = cause instanceof ApiClientError ? cause.message : '语音识别失败，请重试。'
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

function selectCitation(messageId: string, citationId: string) { selectedAssistantId.value = messageId; selectedCitationId.value = citationId }
function handleFeedback(messageId: string, payload: { type: 'helpful' | 'unhelpful'; reason?: string; comment?: string }) {
  const message = session.messages.find((item): item is AssistantMessage => item.id === messageId && item.role === 'assistant')
  if (!message || !message.result.request_id || message.feedbackSubmitted) return
  apiClient.submitFeedback({ request_id: message.result.request_id, feedback_type: payload.type, feedback_reason: payload.reason, feedback_comment: payload.comment })
    .then(() => session.markFeedbackSubmitted(messageId))
    .catch(() => { error.value = '反馈未提交，请稍后重试。' })
}
</script>

<template>
  <section class="chat-view" :class="isEmpty ? 'chat-view--empty' : 'chat-view--active'">
    <div class="chat-stage">
      <!-- 空态居中极光 Hero -->
      <header v-if="isEmpty" class="hero-intro">
        <div class="hero-pill">
          <span class="hero-dot" aria-hidden="true" />
          <span>当前知识库</span>
          <strong>{{ activeManual }}</strong>
        </div>
        <h1>让技术文档<span class="hero-gradient">直接回答产品与方案问题</span></h1>
        <p>每条核心结论绑定原文档页码与段落核验，无可靠依据时主动拒答。</p>
      </header>

      <!-- 就绪度告警条 -->
      <div
        v-if="readinessMessage"
        class="readiness-panel"
        :class="{ danger: session.apiReachability === 'unavailable' || session.knowledgeBaseListState === 'error' }"
      >
        <strong>{{ session.canQueryActiveKnowledgeBase ? '当前知识库可查询' : '当前知识库不可查询' }}</strong>
        <p>{{ readinessMessage }}</p>
        <RouterLink v-if="session.hasAdminAccess && session.knowledgeBaseListState === 'empty'" to="/admin/knowledge-bases">
          进入知识库管理
        </RouterLink>
      </div>

      <!-- 对话态：无外框舒展时间线 -->
      <div v-if="!isEmpty" class="stream-flow">
        <ChatTimeline
          :messages="session.messages"
          :pending="pending"
          @select-citation="selectCitation"
          @retry="submitQuestion"
          @feedback="handleFeedback"
        />
      </div>

      <!-- 朗读工具条紧贴最新回答底部 -->
      <div v-if="latestAnswer && !pending" class="speak-row">
        <button
          type="button"
          class="speak"
          :disabled="speech.state.value === 'synthesizing'"
          :aria-label="speech.state.value === 'playing' ? '停止朗读' : '朗读回答'"
          @click="toggleSpeech"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" />
            <path d="M15.54 8.46a5 5 0 0 1 0 7.07" />
          </svg>
          <span>{{ speech.state.value === 'playing' ? '停止朗读' : speech.state.value === 'synthesizing' ? '正在合成…' : '朗读回答' }}</span>
        </button>
        <span v-if="speech.state.value === 'playing'" class="speak-hint">正在朗读最新回答</span>
      </div>

      <!-- Keep the live region mounted. Announce transitions instead of replaying every streamed fragment. -->
      <div class="chat-announcement" role="status">
        {{ pending?.stage === 'retrieving' ? '正在检索文档' : pending ? '正在生成回答' : isEmpty ? '' : '本轮生成已结束' }}
      </div>
    </div>

    <!-- 保持单一 ChatComposer 始终挂载，防止空态提交切换布局时销毁草稿或焦点 -->
    <div class="composer-shell" :class="{ 'composer-shell--docked': !isEmpty }">
      <div class="composer-inner">
        <button v-if="pending && !following" type="button" class="jump-to-latest" @click="followLatest">
          <span aria-hidden="true">↓</span> 回到最新进度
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

        <aside v-if="isEmpty" class="empty-prompts" aria-label="常见问题">
          <div class="prompts-head">
            <span class="prompts-kicker mono">QUICK START</span>
            <h2>高频技术问题</h2>
          </div>
          <HighFrequencyPrompts @submit="handlePrompt" />
        </aside>

        <p class="scope-note">当前范围：产品技术文档问答 · 只读图谱 · 管理功能需要单独验证</p>
      </div>
    </div>

    <div ref="conversationEnd" aria-hidden="true" />

    <EvidenceDrawer
      :visible="Boolean(selectedCitationId)"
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
  flex-direction: column;
  width: 100%;
  min-height: calc(100vh - 56px);
  min-height: calc(100dvh - 56px);
  background-image: var(--color-aurora);
  background-repeat: no-repeat;
}

.chat-view--empty {
  justify-content: center;
  padding: clamp(24px, 5vh, 52px) clamp(16px, 3vw, 28px) 32px;
}

.chat-view--active {
  padding: 0;
}

.chat-stage {
  width: 100%;
  max-width: 860px;
  margin-inline: auto;
  min-width: 0;
}

.chat-view--active .chat-stage {
  flex: 1 0 auto;
  padding: 28px clamp(16px, 3vw, 24px) 20px;
}

/* 硅基流动风格居中 Hero */
.hero-intro {
  text-align: center;
  margin-bottom: 24px;
}

.hero-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  padding: 5px 14px;
  margin-bottom: 16px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  box-shadow: var(--shadow-panel);
  font-size: 12px;
  color: var(--color-muted);
}

.hero-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--color-brand-gradient);
  box-shadow: 0 0 0 3px var(--color-brand-soft);
}

.hero-pill strong {
  color: var(--color-ink);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hero-intro h1 {
  margin: 0;
  font-size: clamp(28px, 3.4vw, 42px);
  font-weight: 700;
  letter-spacing: -0.03em;
  line-height: 1.18;
  color: var(--color-ink);
}

.hero-gradient {
  background: var(--color-brand-gradient);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}

.hero-intro p {
  margin: 12px auto 0;
  max-width: 560px;
  color: var(--color-muted);
  font-size: 14px;
  line-height: 1.65;
}

/* 服务与知识库就绪度告警条 */
.readiness-panel {
  margin: 0 auto 18px;
  padding: 13px 16px;
  border: 1px solid var(--color-amber-border);
  border-radius: 14px;
  background: var(--color-amber-soft);
  font-size: 13.5px;
  line-height: 1.6;
}

.readiness-panel strong {
  display: block;
  color: var(--color-amber);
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
  font-weight: 600;
  text-decoration: none;
}

.readiness-panel a:hover {
  text-decoration: underline;
}

/* 对话流与工具条 */
.stream-flow {
  min-width: 0;
}

.speak-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 12px 0 0;
  padding-inline-start: 44px;
}

.speak {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 0 13px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-pill);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 600;
  transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;
}

.speak:enabled:hover {
  border-color: var(--color-brand-border);
  background: var(--color-brand-soft);
  color: var(--color-brand);
}

.speak:disabled {
  cursor: wait;
  opacity: 0.65;
}

.speak svg {
  width: 14px;
  height: 14px;
}

.speak-hint {
  color: var(--color-brand);
  font-size: 12px;
  font-weight: 500;
}

/* Composer 外壳：空态居中排布，有消息时无缝过渡到底部悬浮渐隐坞 */
.composer-shell {
  width: 100%;
  min-width: 0;
}

.composer-inner {
  width: 100%;
  max-width: 860px;
  margin-inline: auto;
}

.composer-shell--docked {
  position: sticky;
  bottom: 0;
  z-index: 8;
  margin-top: auto;
  padding: 18px clamp(16px, 3vw, 24px) 12px;
  background: var(--color-dock-fade);
}

.jump-to-latest {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  margin: 0 auto 10px;
  padding: 0 14px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  color: var(--color-brand);
  background: var(--color-surface);
  box-shadow: var(--shadow-floating);
  font-size: 12px;
  font-weight: 600;
}

.jump-to-latest:hover {
  background: var(--color-brand-soft);
}

.empty-prompts {
  margin-top: 24px;
}

.prompts-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
  padding-inline: 2px;
}

.prompts-kicker {
  color: var(--color-brand);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

.prompts-head h2 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-ink-secondary);
}

.scope-note {
  margin: 12px 0 0;
  color: var(--color-muted);
  font-size: 11.5px;
  text-align: center;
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
  .chat-view--empty {
    justify-content: flex-start;
    padding: 20px 14px 28px;
  }

  .hero-intro {
    margin-bottom: 18px;
  }

  .hero-intro h1 {
    font-size: 26px;
  }

  .speak-row {
    padding-inline-start: 0;
  }

  .composer-shell--docked {
    padding: 14px 12px 10px;
  }
}
</style>
