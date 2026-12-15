<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '../app/stores/session'
import { ApiClient, ApiClientError, apiClient } from '../api/client'
import AppStatusBadge from '../components/AppStatusBadge.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import CommandPalette from '../components/CommandPalette.vue'
import { useI18n, type Locale } from '../i18n'
import { getFocusableElements, trapTabKey } from '../utils/focus'

const { locale, t, setLocale } = useI18n()

const session = useSessionStore()
const route = useRoute()
const router = useRouter()
const pendingKb = ref('')
const showClearDialog = ref(false)
const showMobileNav = ref(false)
const showPasswordDialog = ref(false)
const currentPassword = ref('')
const newPassword = ref('')
const confirmNewPassword = ref('')
const passwordBusy = ref(false)
const passwordError = ref('')
const passwordSuccess = ref('')
const theme = ref<'light' | 'dark'>('dark')
const showCommandPalette = ref(false)
const railRef = useTemplateRef<HTMLElement>('railRef')
const mobileMenuBtn = useTemplateRef<HTMLButtonElement>('mobileMenuBtn')

const isAdminPage = computed(() => Boolean(route.meta.requiresAdmin) || route.path === '/admin/login')
const activeManualName = computed(() => {
  const matched = session.knowledgeBases.find((kb) => kb.id === session.activeKnowledgeBaseId)
  if (matched) return matched.name
  return session.knowledgeBaseListState === 'empty' ? t('topbar.kbEmpty') : t('topbar.kbSelect')
})
const pageTitle = computed(() => {
  if (isAdminPage.value) return t('topbar.pageAdmin')
  if (route.path === '/graph') return t('topbar.pageGraph')
  return t('topbar.pageChat')
})
const statusLabel = computed(() => {
  if (session.apiReachability === 'loading' || session.knowledgeBaseListState === 'loading') return t('status.checking')
  if (session.apiReachability === 'unavailable') return t('status.unavailable')
  if (session.knowledgeBaseListState === 'error') return t('status.kbListError')
  if (session.knowledgeBaseListState === 'empty') return t('status.kbEmpty')
  if (session.activeKnowledgeBaseState === 'not_ready') return t('status.kbNotReady')
  if (session.canQueryActiveKnowledgeBase) return t('status.apiReady')
  return t('status.selectKb')
})
const statusTone = computed(() =>
  session.canQueryActiveKnowledgeBase
    ? 'success'
    : (session.apiReachability === 'loading' || session.knowledgeBaseListState === 'loading' ? 'neutral' : 'warning'),
)

function applyTheme(next: 'light' | 'dark') {
  theme.value = next
  if (typeof document !== 'undefined') {
    document.documentElement.dataset.theme = next
  }
  try {
    globalThis.localStorage?.setItem('ira-theme-v2', next)
  } catch {
    // 测试或隐私模式禁用本地存储时跳过持久化
  }
}

function toggleTheme() {
  applyTheme(theme.value === 'dark' ? 'light' : 'dark')
}

function closeMobileNav() {
  showMobileNav.value = false
}

function handleGlobalShortcut(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    showCommandPalette.value = !showCommandPalette.value
  }
}

function openCommandPalette() {
  closeMobileNav()
  showCommandPalette.value = true
}

function handleMobileNavKeydown(event: KeyboardEvent) {
  if (!showMobileNav.value) return
  if (event.key === 'Escape') {
    event.preventDefault()
    closeMobileNav()
    return
  }
  if (event.key === 'Tab' && railRef.value) {
    trapTabKey(event, railRef.value)
  }
}

function handleWindowResize() {
  if (typeof window !== 'undefined' && window.innerWidth > 900 && showMobileNav.value) {
    closeMobileNav()
  }
}

watch(
  showMobileNav,
  (open, prevOpen) => {
    if (open) {
      window.removeEventListener('keydown', handleMobileNavKeydown)
      window.addEventListener('keydown', handleMobileNavKeydown)
      if (!railRef.value) return
      // 打开瞬间 .rail--open 的 visibility 为 0s 立即生效，触发样式计算后同步移入焦点
      const first = getFocusableElements(railRef.value)[0]
      ;(first ?? railRef.value).focus()
      return
    }
    if (prevOpen) {
      window.removeEventListener('keydown', handleMobileNavKeydown)
      if (mobileMenuBtn.value?.isConnected) {
        mobileMenuBtn.value.focus()
      }
    }
  },
  { flush: 'post' },
)

onMounted(() => {
  window.addEventListener('resize', handleWindowResize)
  window.addEventListener('keydown', handleGlobalShortcut)
  let initialTheme: 'light' | 'dark' = 'dark'
  try {
    const saved = globalThis.localStorage?.getItem('ira-theme-v2')
    if (saved === 'dark' || saved === 'light') initialTheme = saved
  } catch {
    // 忽略本地存储读取异常
  }
  // 默认深色（Linear 曜石黑），用户选择过浅色时沿用
  theme.value = initialTheme
  if (typeof document !== 'undefined') document.documentElement.dataset.theme = initialTheme
  void loadReadiness()
  if (session.hasAdminAccess) {
    void verifyRestoredAdminSession()
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleMobileNavKeydown)
  window.removeEventListener('resize', handleWindowResize)
  window.removeEventListener('keydown', handleGlobalShortcut)
})

async function loadReadiness() {
  session.setReadiness({ apiReachability: 'loading', knowledgeBaseListState: 'loading', knowledgeBaseError: '' })
  try {
    await apiClient.health()
    session.setReadiness({ apiReachability: 'available' })
  } catch {
    session.setReadiness({
      apiReachability: 'unavailable',
      knowledgeBaseListState: 'error',
      knowledgeBaseError: t('error.apiUnavailable'),
      knowledgeBases: [],
    })
    return
  }
  try {
    const items = await apiClient.listKnowledgeBases()
    session.setReadiness({
      knowledgeBases: items,
      knowledgeBaseListState: items.length ? 'success' : 'empty',
      knowledgeBaseError: '',
    })
    if (!session.activeKnowledgeBaseId && items[0]) {
      const readyKnowledgeBase = items.find((item) => (item.active_document_count ?? item.document_count) > 0)
      session.selectKnowledgeBase((readyKnowledgeBase ?? items[0]).id)
    }
  } catch (cause) {
    const message = cause instanceof Error ? cause.message : t('error.kbListUnavailable')
    session.setReadiness({ knowledgeBaseListState: 'error', knowledgeBaseError: message, knowledgeBases: [] })
  }
}

function requestKnowledgeBaseChange(id: string) {
  if (id === session.activeKnowledgeBaseId) return
  if (session.messages.length) {
    pendingKb.value = id
    return
  }
  session.selectKnowledgeBase(id)
}

function confirmKnowledgeBaseChange() {
  session.clearChat()
  session.selectKnowledgeBase(pendingKb.value)
  pendingKb.value = ''
}

function clearChat() {
  if (session.messages.length) showClearDialog.value = true
}

async function verifyRestoredAdminSession() {
  try {
    await new ApiClient('', () => session.adminToken).verifyAdminAccess()
  } catch (cause) {
    const status = cause instanceof ApiClientError ? cause.status : null
    if (status === 401 || status === 403) {
      session.leaveAdminMode()
      if (route.meta.requiresAdmin) {
        void router.replace({ path: '/admin/login', query: { redirect: route.fullPath } })
      }
    }
  }
}

function openPasswordDialog() {
  currentPassword.value = ''
  newPassword.value = ''
  confirmNewPassword.value = ''
  passwordError.value = ''
  passwordSuccess.value = ''
  showPasswordDialog.value = true
  closeMobileNav()
}

function closePasswordDialog() {
  if (passwordBusy.value) return
  showPasswordDialog.value = false
}

async function submitPasswordChange() {
  if (passwordBusy.value) return
  if (!newPassword.value || !newPassword.value.trim()) {
    passwordError.value = t('adminPassword.newEmpty')
    return
  }
  if (newPassword.value.length < 6) {
    passwordError.value = t('adminPassword.tooShort')
    return
  }
  if (newPassword.value !== confirmNewPassword.value) {
    passwordError.value = t('adminPassword.mismatch')
    return
  }
  passwordBusy.value = true
  passwordError.value = ''
  passwordSuccess.value = ''
  try {
    const result = await new ApiClient('', () => session.adminToken).changeAdminPassword({
      currentPassword: currentPassword.value,
      newPassword: newPassword.value,
      confirmPassword: confirmNewPassword.value,
    })
    session.enterAdminMode(result.token, { persist: true })
    passwordSuccess.value = t('adminPassword.saved')
    currentPassword.value = ''
    newPassword.value = ''
    confirmNewPassword.value = ''
  } catch (cause) {
    if (cause instanceof ApiClientError && cause.status === 401) {
      passwordError.value = t('adminPassword.currentWrong')
    } else if (cause instanceof ApiClientError && cause.message) {
      passwordError.value = cause.message
    } else {
      passwordError.value = t('adminPassword.saveFailed')
    }
  } finally {
    passwordBusy.value = false
  }
}

function leaveAdmin() {
  const token = session.adminToken
  session.leaveAdminMode()
  if (token) {
    void new ApiClient('', () => token).logoutAdmin().catch(() => undefined)
  }
  router.push('/chat')
}
</script>

<template>
  <div class="workspace-shell" @keydown.esc="closeMobileNav">
    <div v-if="showMobileNav" class="mobile-backdrop" @click="closeMobileNav" />

    <aside
      id="workspace-navigation"
      ref="railRef"
      tabindex="-1"
      class="rail"
      :class="{ 'rail--open': showMobileNav }"
      :role="showMobileNav ? 'dialog' : undefined"
      :aria-modal="showMobileNav ? 'true' : undefined"
      :aria-label="showMobileNav ? t('nav.drawerAria') : undefined"
      @keydown.esc="closeMobileNav"
    >
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M12 3 4.5 7.5v9L12 21l7.5-4.5v-9L12 3Z" />
            <path d="M4.5 7.5 12 12l7.5-4.5M12 12v9" />
          </svg>
        </span>
        <div class="brand-copy">
          <strong>{{ t('brand.title') }}</strong>
          <small class="mono">{{ t('brand.subtitle') }}</small>
        </div>
      </div>

      <nav :aria-label="t('nav.mainAria')" @click="closeMobileNav">
        <p class="nav-label">{{ t('nav.toolsSection') }}</p>
        <RouterLink to="/chat">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
          </svg>
          <span>{{ t('nav.chat') }}</span>
        </RouterLink>
        <RouterLink to="/graph">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <circle cx="6" cy="12" r="2.5" />
            <circle cx="18" cy="6" r="2.5" />
            <circle cx="18" cy="18" r="2.5" />
            <path d="M8.3 10.8 15.7 7.2M8.3 13.2l7.4 3.6" />
          </svg>
          <span>{{ t('nav.graph') }}</span>
        </RouterLink>

        <p v-if="session.hasAdminAccess" class="nav-label nav-label--admin">{{ t('nav.adminSection') }}</p>
        <RouterLink v-if="session.hasAdminAccess" to="/admin/knowledge-bases">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <ellipse cx="12" cy="5" rx="8" ry="3" />
            <path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6" />
          </svg>
          <span>{{ t('nav.kbs') }}</span>
        </RouterLink>
        <RouterLink v-if="session.hasAdminAccess" to="/admin/documents">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
            <path d="M14 2v6h6M8 13h8M8 17h6" />
          </svg>
          <span>{{ t('nav.documents') }}</span>
        </RouterLink>
        <RouterLink v-if="session.hasAdminAccess" to="/admin/jobs">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2" />
            <rect x="9" y="3" width="6" height="4" rx="1" />
            <path d="M9 12h6M9 16h4" />
          </svg>
          <span>{{ t('nav.jobs') }}</span>
        </RouterLink>
        <RouterLink v-if="session.hasAdminAccess" to="/admin/generations">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M12 2v4m0 12v4M4.93 4.93l2.83 2.83m8.48 8.48 2.83 2.83M2 12h4m12 0h4M4.93 19.07l2.83-2.83m8.48-8.48 2.83-2.83" />
          </svg>
          <span>{{ t('nav.generations') }}</span>
        </RouterLink>
        <RouterLink v-if="session.hasAdminAccess" to="/admin/evaluation">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M3 3v18h18" />
            <path d="m7 14 4-4 3 3 5-6" />
          </svg>
          <span>{{ t('nav.evaluation') }}</span>
        </RouterLink>
      </nav>

      <div class="rail-footer">
        <button
          type="button"
          class="theme-toggle"
          :aria-label="theme === 'dark' ? t('theme.switchLight') : t('theme.switchDark')"
          @click="toggleTheme"
        >
          <svg v-if="theme === 'dark'" class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41" />
          </svg>
          <svg v-else class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
          </svg>
          <span>{{ theme === 'dark' ? t('theme.light') : t('theme.dark') }}</span>
        </button>

        <RouterLink v-if="!session.hasAdminAccess" class="admin-entry" to="/admin/login" @click="closeMobileNav">
          <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <rect x="3" y="11" width="18" height="11" rx="2" />
            <path d="M7 11V7a5 5 0 0 1 10 0v4" />
          </svg>
          <span>{{ t('admin.entry') }}</span>
        </RouterLink>
        <template v-else>
          <button type="button" class="admin-entry admin-entry--secondary" @click="openPasswordDialog">
            <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.778 7.778 5.5 5.5 0 0 1 7.777-7.777zm0 0L15.5 7.5m0 0l3 3L22 7l-3-3m-3.5 3.5L19 4" />
            </svg>
            <span>{{ t('admin.changePassword') }}</span>
          </button>
          <button type="button" class="admin-entry" @click="leaveAdmin">
            <svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
              <polyline points="16 17 21 12 16 7" />
              <line x1="21" y1="12" x2="9" y2="12" />
            </svg>
            <span>{{ t('admin.exit') }}</span>
          </button>
        </template>
        <small>{{ t('rail.tagline') }}</small>
      </div>
    </aside>

    <main class="main-column" :inert="showMobileNav || undefined" :aria-hidden="showMobileNav ? 'true' : undefined">
      <header class="topbar">
        <div class="topbar-left">
          <button
            ref="mobileMenuBtn"
            type="button"
            class="mobile-menu"
            :aria-label="showMobileNav ? t('nav.closeMenu') : t('nav.openMenu')"
            :aria-expanded="showMobileNav"
            aria-controls="workspace-navigation"
            @click="showMobileNav = !showMobileNav"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M4 6h16M4 12h16M4 18h16" />
            </svg>
          </button>
          <div class="context">
            <span class="context-tag mono">{{ isAdminPage ? t('topbar.adminTag') : t('topbar.studioTag') }}</span>
            <span class="context-sep" aria-hidden="true">/</span>
            <span class="context-title">{{ pageTitle }}</span>
          </div>
        </div>

        <div class="topbar-tools">
          <button type="button" class="cmdk-trigger" :aria-label="t('cmd.trigger')" @click="openCommandPalette">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <span class="cmdk-trigger-label">{{ t('cmd.trigger') }}</span>
            <kbd class="mono">Ctrl K</kbd>
          </button>

          <button
            v-if="route.path === '/chat' && session.messages.length"
            type="button"
            class="clear-session"
            @click="clearChat"
          >
            {{ t('topbar.clearChat') }}
          </button>

          <div class="kb-picker" :class="{ 'kb-picker--disabled': session.knowledgeBaseListState !== 'success' }">
            <svg class="picker-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
              <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
            </svg>
            <label id="kb-picker-label" for="kb-picker-select" class="picker-label">{{ t('topbar.kbLabel') }}</label>
            <span class="picker-select-wrap">
              <span class="picker-value" aria-hidden="true">{{ activeManualName }}</span>
              <svg class="picker-chevron" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m6 8 4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <select
                id="kb-picker-select"
                aria-labelledby="kb-picker-label"
                :value="session.activeKnowledgeBaseId ?? ''"
                :disabled="session.knowledgeBaseListState !== 'success'"
                @change="requestKnowledgeBaseChange(($event.target as HTMLSelectElement).value)"
              >
                <option value="" disabled>{{ session.knowledgeBaseListState === 'empty' ? t('topbar.kbEmptyShort') : t('topbar.kbSelect') }}</option>
                <option v-for="kb in session.knowledgeBases" :key="kb.id" :value="kb.id">{{ kb.name }}</option>
              </select>
            </span>
          </div>

          <AppStatusBadge :label="statusLabel" :tone="statusTone" />

          <button
            v-if="session.apiReachability === 'unavailable' || session.knowledgeBaseListState === 'error'"
            type="button"
            class="retry-status"
            @click="loadReadiness"
          >
            {{ t('topbar.retry') }}
          </button>

          <div class="kb-picker lang-picker">
            <svg class="picker-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <path d="M3.6 9h16.8M3.6 15h16.8M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18" />
            </svg>
            <span class="picker-select-wrap">
              <span class="picker-value lang-value" aria-hidden="true">{{ locale === 'en' ? 'English' : '中文' }}</span>
              <svg class="picker-chevron" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m6 8 4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <select
                id="locale-picker-select"
                :aria-label="t('topbar.langAria')"
                :value="locale"
                @change="setLocale(($event.target as HTMLSelectElement).value as Locale)"
              >
                <option value="zh">中文</option>
                <option value="en">English</option>
              </select>
            </span>
          </div>
        </div>
      </header>

      <div class="page-content" :class="{ 'page-content--chat': route.path === '/chat' }">
        <slot />
      </div>
    </main>

    <ConfirmDialog
      :open="Boolean(pendingKb)"
      :title="t('dialog.switchKbTitle')"
      :description="t('dialog.switchKbDesc')"
      :confirm-label="t('dialog.switchKbConfirm')"
      @cancel="pendingKb = ''"
      @confirm="confirmKnowledgeBaseChange"
    />
    <ConfirmDialog
      :open="showClearDialog"
      :title="t('dialog.clearChatTitle')"
      :description="t('dialog.clearChatDesc')"
      :confirm-label="t('dialog.clearChatConfirm')"
      @cancel="showClearDialog = false"
      @confirm="showClearDialog = false; session.clearChat()"
    />
    <CommandPalette
      :open="showCommandPalette"
      :theme="theme"
      @close="showCommandPalette = false"
      @toggle-theme="toggleTheme"
      @clear-chat="clearChat"
    />

    <Teleport to="body">
      <div
        v-if="showPasswordDialog"
        class="pwd-backdrop"
        role="presentation"
        @click.self="closePasswordDialog"
        @keydown.esc="closePasswordDialog"
      >
        <section class="pwd-dialog" role="dialog" aria-modal="true" :aria-label="t('adminPassword.title')">
          <p class="pwd-kicker mono">{{ t('adminPassword.kicker') }}</p>
          <h2>{{ t('adminPassword.title') }}</h2>
          <p class="pwd-desc">{{ t('adminPassword.desc') }}</p>
          <form class="pwd-form" @submit.prevent="submitPasswordChange">
            <label for="pwd-current">{{ t('adminPassword.currentLabel') }}</label>
            <input
              id="pwd-current"
              v-model="currentPassword"
              type="password"
              autocomplete="current-password"
              :placeholder="t('adminPassword.currentPlaceholder')"
              :disabled="passwordBusy"
              @input="passwordError = ''; passwordSuccess = ''"
            />

            <label for="pwd-new">{{ t('adminPassword.newLabel') }}</label>
            <input
              id="pwd-new"
              v-model="newPassword"
              type="password"
              autocomplete="new-password"
              :placeholder="t('adminPassword.newPlaceholder')"
              :disabled="passwordBusy"
              @input="passwordError = ''; passwordSuccess = ''"
            />

            <label for="pwd-confirm">{{ t('adminPassword.confirmLabel') }}</label>
            <input
              id="pwd-confirm"
              v-model="confirmNewPassword"
              type="password"
              autocomplete="new-password"
              :placeholder="t('adminPassword.confirmPlaceholder')"
              :disabled="passwordBusy"
              @input="passwordError = ''; passwordSuccess = ''"
            />

            <p v-if="passwordError" class="pwd-alert pwd-alert--error" role="alert">{{ passwordError }}</p>
            <p v-if="passwordSuccess" class="pwd-alert pwd-alert--ok" role="status">{{ passwordSuccess }}</p>

            <div class="pwd-actions">
              <button type="button" class="pwd-btn pwd-btn--quiet" :disabled="passwordBusy" @click="closePasswordDialog">
                {{ t('dialog.cancel') }}
              </button>
              <button type="submit" class="pwd-btn pwd-btn--primary" :disabled="passwordBusy">
                {{ passwordBusy ? t('adminPassword.saveBusy') : t('adminPassword.saveIdle') }}
              </button>
            </div>
          </form>
        </section>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.workspace-shell {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 224px minmax(0, 1fr);
  background: var(--color-canvas);
}

/* Linear 紧凑侧栏 */
.rail {
  position: sticky;
  top: 0;
  height: 100vh;
  z-index: 20;
  display: flex;
  flex-direction: column;
  padding: 12px 10px 12px;
  border-right: 1px solid var(--color-rail-border);
  background: var(--color-rail-bg);
  color: var(--color-rail-ink);
  transition: background-color 0.18s ease, border-color 0.18s ease;
}

.rail:focus {
  outline: none;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 8px 14px;
  margin-bottom: 8px;
}

.brand-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 28px;
  height: 28px;
  border: 1px solid var(--color-line-strong);
  border-radius: 7px;
  background: linear-gradient(180deg, var(--color-surface-muted), var(--color-surface));
  box-shadow: var(--color-inner-highlight);
  color: var(--color-ink);
}

.brand-mark svg {
  width: 16px;
  height: 16px;
}

.brand-copy {
  min-width: 0;
}

.brand strong {
  display: block;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.brand small {
  display: block;
  margin-top: 1px;
  color: var(--color-rail-muted);
  font-size: 9.5px;
  font-weight: 500;
  letter-spacing: 0.1em;
}

nav {
  display: flex;
  flex-direction: column;
  gap: 1px;
  overflow-y: auto;
}

.nav-label {
  margin: 10px 10px 4px;
  color: var(--color-rail-muted);
  font-size: 11px;
  font-weight: 500;
}

.nav-label--admin {
  margin-top: 18px;
  color: var(--color-rail-admin);
}

nav a,
.theme-toggle,
.admin-entry {
  position: relative;
  display: flex;
  align-items: center;
  gap: 9px;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-control);
  color: var(--color-rail-ink);
  background: transparent;
  font-size: 13px;
  font-weight: 500;
  text-decoration: none;
  text-align: left;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.nav-icon {
  flex: none;
  width: 15px;
  height: 15px;
  opacity: 0.85;
}

nav a:hover,
.theme-toggle:hover {
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
}

nav a.router-link-active {
  background: var(--color-rail-active-bg);
  color: var(--color-rail-active-ink);
  box-shadow: var(--color-inner-highlight);
}

nav a.router-link-active .nav-icon {
  color: var(--color-rail-accent);
  opacity: 1;
}

.rail-footer {
  display: grid;
  gap: 2px;
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--color-rail-border);
}

.theme-toggle,
.admin-entry {
  width: 100%;
}

.admin-entry {
  color: var(--color-rail-ink);
}

.admin-entry:hover {
  background: var(--color-rail-hover-bg);
  color: var(--color-ink);
}

.admin-entry--secondary {
  color: var(--color-rail-ink);
}

.rail-footer small {
  display: block;
  margin: 8px 10px 0;
  color: var(--color-rail-ink);
  opacity: 0.8;
  font-size: 10.5px;
  line-height: 1.5;
}

/* 管理员密码弹窗 */
.pwd-backdrop {
  position: fixed;
  inset: 0;
  z-index: 35;
  display: grid;
  place-items: center;
  padding: 20px;
  background: var(--color-backdrop);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.pwd-dialog {
  width: min(420px, 100%);
  padding: 22px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-card);
  background: var(--color-surface-elevated);
  box-shadow: var(--color-inner-highlight), var(--shadow-overlay);
}

.pwd-kicker {
  margin: 0 0 8px;
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.1em;
}

.pwd-dialog h2 {
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--color-ink);
}

.pwd-desc {
  margin: 0 0 16px;
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.6;
}

.pwd-form {
  display: grid;
  gap: 8px;
}

.pwd-form label {
  margin-top: 4px;
  color: var(--color-ink-secondary);
  font-size: 12px;
  font-weight: 500;
}

.pwd-form input {
  width: 100%;
  min-height: 36px;
  padding: 0 11px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-ink);
  font-size: 13px;
}

.pwd-form input:focus {
  outline: none;
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.pwd-alert {
  margin: 4px 0 0;
  padding: 8px 10px;
  border-radius: var(--radius-control);
  font-size: 12.5px;
  font-weight: 500;
}

.pwd-alert--error {
  border: 1px solid var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.pwd-alert--ok {
  border: 1px solid var(--color-success-border);
  background: var(--color-success-soft);
  color: var(--color-success);
}

.pwd-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}

.pwd-btn {
  min-height: 32px;
  padding: 0 14px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  font-size: 12.5px;
  font-weight: 500;
}

.pwd-btn--quiet {
  color: var(--color-ink-secondary);
  background: var(--color-surface);
}

.pwd-btn--quiet:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.pwd-btn--primary {
  border: 0;
  color: var(--color-cta-ink);
  background: var(--color-cta-bg);
  box-shadow: var(--color-cta-shadow);
  font-weight: 600;
}

.pwd-btn--primary:hover:enabled {
  background: var(--color-cta-hover);
}

/* 主内容区与 52px 发丝线顶部栏 */
.main-column {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  min-height: 52px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px clamp(14px, 2.4vw, 24px);
  border-bottom: 1px solid var(--color-line);
  background: var(--color-surface-glass);
  backdrop-filter: blur(16px) saturate(140%);
  -webkit-backdrop-filter: blur(16px) saturate(140%);
}

.topbar-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.context {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.context-tag {
  flex: none;
  color: var(--color-muted);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.1em;
}

.context-sep {
  color: var(--color-subtle);
  font-size: 13px;
}

.context-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--color-ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.topbar-tools {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

/* Ctrl K 命令面板触发器 */
.cmdk-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-height: 30px;
  padding: 0 6px 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight);
  font-size: 12px;
  white-space: nowrap;
  transition: border-color 0.12s ease, color 0.12s ease;
}

.cmdk-trigger:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.cmdk-trigger svg {
  width: 14px;
  height: 14px;
}

.cmdk-trigger kbd {
  padding: 1px 5px;
  border: 1px solid var(--color-line-strong);
  border-radius: 4px;
  color: var(--color-muted);
  background: var(--color-surface-subtle);
  font-size: 10px;
}

.clear-session {
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  transition: color 0.12s ease, border-color 0.12s ease, background-color 0.12s ease;
}

.clear-session:hover {
  border-color: var(--color-danger-border);
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

/* 精密知识库 / 语言选择器 */
.kb-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  min-height: 30px;
  padding: 0 9px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  box-shadow: var(--color-inner-highlight);
  cursor: pointer;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}

.kb-picker--disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.kb-picker:hover:not(.kb-picker--disabled) {
  border-color: var(--color-line-hover);
}

.kb-picker:focus-within {
  border-color: var(--color-brand-border);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.picker-icon {
  flex: none;
  width: 13px;
  height: 13px;
  color: var(--color-muted);
}

.picker-label {
  color: var(--color-muted);
  font-size: 11.5px;
  font-weight: 400;
  white-space: nowrap;
}

.picker-select-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  padding: 2px 0;
}

.picker-value {
  max-width: 190px;
  color: var(--color-ink);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.25;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.picker-chevron {
  flex: none;
  width: 13px;
  height: 13px;
  color: var(--color-subtle);
  pointer-events: none;
}

.kb-picker select {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  border: 0;
  color: var(--color-ink);
  background: var(--color-surface);
  font-size: 12.5px;
  cursor: pointer;
}

.kb-picker select:disabled {
  cursor: not-allowed;
}

.retry-status {
  min-height: 30px;
  padding: 0 11px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  color: var(--color-ink-secondary);
  background: var(--color-surface);
  font-size: 12px;
  font-weight: 500;
}

.retry-status:hover {
  border-color: var(--color-line-hover);
  color: var(--color-ink);
}

.page-content {
  flex: 1;
  padding: 24px clamp(16px, 3vw, 32px) 52px;
}

.page-content--chat {
  padding: 0;
  display: flex;
  flex-direction: column;
}

.mobile-menu,
.mobile-backdrop {
  display: none;
}

@media (max-width: 1180px) {
  .cmdk-trigger-label {
    display: none;
  }
}

@media (max-width: 900px) {
  .workspace-shell {
    display: block;
  }

  .rail {
    position: fixed;
    left: 0;
    width: 248px;
    visibility: hidden;
    transform: translateX(-100%);
    transition: transform 0.2s ease, visibility 0s linear 0.2s;
    box-shadow: var(--shadow-overlay);
  }

  .rail--open {
    visibility: visible;
    transform: translateX(0);
    /* 打开时不延迟 visibility，确保抽屉内控件在首个微任务即可接收焦点 */
    transition: transform 0.2s ease, visibility 0s;
  }

  .mobile-backdrop {
    position: fixed;
    z-index: 19;
    inset: 0;
    display: block;
    background: var(--color-backdrop);
    backdrop-filter: blur(4px);
  }

  .mobile-menu {
    display: inline-grid;
    place-items: center;
    width: 32px;
    height: 32px;
    border: 1px solid var(--color-line-strong);
    border-radius: var(--radius-control);
    color: var(--color-ink);
    background: var(--color-surface);
  }

  .mobile-menu svg {
    width: 16px;
    height: 16px;
  }
}

@media (max-width: 640px) {
  .topbar-tools .status-badge,
  .picker-icon,
  .context,
  .cmdk-trigger {
    display: none;
  }

  /* 移动端在视觉上隐藏标签文本，但保留可读 DOM，使 <select> 的可访问名称稳定为“当前知识库” */
  .picker-label {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
    border: 0;
  }

  .kb-picker {
    padding: 0 8px;
  }

  .picker-value {
    max-width: 132px;
  }

  .page-content:not(.page-content--chat) {
    padding: 18px 14px 40px;
  }
}
</style>
