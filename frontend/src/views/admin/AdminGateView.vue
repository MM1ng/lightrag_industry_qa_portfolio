<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiClient, ApiClientError, apiClient } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'
import { useI18n } from '../../i18n'

type GateMode = 'loading' | 'setup' | 'login' | 'apikey'

const { t } = useI18n()

const mode = ref<GateMode>('loading')
const passwordConfigured = ref<boolean | null>(null)
const minPasswordLength = ref(6)
const statusError = ref(false)

const password = ref('')
const confirmPassword = ref('')
const token = ref('')
const error = ref<{ message: string; field: 'password' | 'confirm' | 'token' | 'form' } | null>(null)
const checking = ref(false)

const passwordInput = useTemplateRef<HTMLInputElement>('passwordInput')
const confirmInput = useTemplateRef<HTMLInputElement>('confirmInput')
const tokenInput = useTemplateRef<HTMLInputElement>('tokenInput')

const session = useSessionStore()
const router = useRouter()
const route = useRoute()

const pageHeading = computed(() => {
  if (mode.value === 'setup') return t('adminGate.setupTitle')
  if (mode.value === 'login') return t('adminGate.loginTitle')
  return t('adminGate.title')
})

const cardHeading = computed(() => {
  if (mode.value === 'setup') return t('adminGate.setupCardTitle')
  if (mode.value === 'login') return t('adminGate.loginCardTitle')
  if (mode.value === 'apikey') return t('adminGate.apiKeyCardTitle')
  return t('adminGate.cardTitle')
})

const cardSubheading = computed(() => {
  if (mode.value === 'setup') return t('adminGate.setupCardSub')
  if (mode.value === 'login') return t('adminGate.loginCardSub')
  if (mode.value === 'apikey') return t('adminGate.apiKeyCardSub')
  return t('adminGate.cardSub')
})

function redirectTarget(): string {
  return typeof route.query.redirect === 'string' && route.query.redirect
    ? route.query.redirect
    : '/admin/knowledge-bases'
}

async function loadAuthStatus() {
  mode.value = 'loading'
  statusError.value = false
  error.value = null
  try {
    const status = await apiClient.getAdminAuthStatus()
    passwordConfigured.value = status.password_configured
    minPasswordLength.value = status.min_password_length || 6
    mode.value = status.password_configured ? 'login' : 'setup'
    await nextTick()
    passwordInput.value?.focus()
  } catch {
    statusError.value = true
    mode.value = 'login'
  }
}

onMounted(() => {
  void loadAuthStatus()
})

function switchToApiKey() {
  error.value = null
  mode.value = 'apikey'
  void nextTick().then(() => tokenInput.value?.focus())
}

function switchBackToPassword() {
  error.value = null
  if (passwordConfigured.value === null) {
    void loadAuthStatus()
    return
  }
  mode.value = passwordConfigured.value ? 'login' : 'setup'
  void nextTick().then(() => passwordInput.value?.focus())
}

async function focusErrorField() {
  if (!error.value) return
  await nextTick()
  if (error.value.field === 'password') passwordInput.value?.focus()
  else if (error.value.field === 'confirm') confirmInput.value?.focus()
  else if (error.value.field === 'token') tokenInput.value?.focus()
}

async function submitSetup() {
  const pwd = password.value
  const confirmPwd = confirmPassword.value
  if (!pwd || !pwd.trim()) {
    error.value = { message: t('adminGate.setupPasswordEmpty'), field: 'password' }
    await focusErrorField()
    return
  }
  if (pwd.length < minPasswordLength.value) {
    error.value = {
      message: t('adminGate.passwordTooShort', { min: minPasswordLength.value }),
      field: 'password',
    }
    await focusErrorField()
    return
  }
  if (pwd !== confirmPwd) {
    error.value = { message: t('adminGate.passwordMismatch'), field: 'confirm' }
    await focusErrorField()
    return
  }

  checking.value = true
  error.value = null
  try {
    const result = await apiClient.setupAdminPassword(pwd, confirmPwd)
    session.enterAdminMode(result.token, { persist: true })
    await router.replace(redirectTarget())
  } catch (cause) {
    if (cause instanceof ApiClientError) {
      if (cause.status === 409 && cause.code === 'ADMIN_PASSWORD_ALREADY_SET') {
        passwordConfigured.value = true
        mode.value = 'login'
        confirmPassword.value = ''
        error.value = { message: t('adminGate.passwordAlreadySet'), field: 'password' }
      } else if (cause.status === 422) {
        error.value = { message: cause.message || t('adminGate.passwordTooShort', { min: minPasswordLength.value }), field: 'password' }
      } else {
        error.value = { message: t('adminGate.tokenError'), field: 'form' }
      }
    } else {
      error.value = { message: t('adminGate.tokenError'), field: 'form' }
    }
  } finally {
    checking.value = false
  }
  await focusErrorField()
}

async function submitPasswordLogin() {
  const pwd = password.value
  if (!pwd || !pwd.trim()) {
    error.value = { message: t('adminGate.passwordEmpty'), field: 'password' }
    await focusErrorField()
    return
  }

  checking.value = true
  error.value = null
  try {
    const result = await apiClient.loginAdminPassword(pwd)
    session.enterAdminMode(result.token, { persist: true })
    await router.replace(redirectTarget())
  } catch (cause) {
    if (cause instanceof ApiClientError) {
      if (cause.status === 401) {
        error.value = { message: t('adminGate.passwordInvalid'), field: 'password' }
      } else if (cause.status === 409 && cause.code === 'ADMIN_PASSWORD_NOT_CONFIGURED') {
        passwordConfigured.value = false
        mode.value = 'setup'
        password.value = ''
        confirmPassword.value = ''
        error.value = { message: t('adminGate.setupPasswordEmpty'), field: 'password' }
      } else {
        error.value = { message: cause.message || t('adminGate.tokenError'), field: 'form' }
      }
    } else {
      error.value = { message: t('adminGate.tokenError'), field: 'form' }
    }
  } finally {
    checking.value = false
  }
  await focusErrorField()
}

async function submitApiKey() {
  const credential = token.value.trim()
  if (!credential) {
    error.value = { message: t('adminGate.tokenEmpty'), field: 'token' }
    await focusErrorField()
    return
  }
  checking.value = true
  error.value = null
  try {
    await new ApiClient('', () => credential).verifyAdminAccess()
    session.enterAdminMode(credential, { persist: true })
    await router.replace(redirectTarget())
  } catch (cause) {
    const status = cause instanceof ApiClientError ? cause.status : null
    if (status === 401) {
      error.value = { message: t('adminGate.tokenInvalid'), field: 'token' }
    } else if (status === 403) {
      error.value = { message: t('adminGate.tokenForbidden'), field: 'token' }
    } else {
      error.value = { message: t('adminGate.tokenError'), field: 'form' }
    }
  } finally {
    checking.value = false
  }
  await focusErrorField()
}

async function handleSubmit() {
  if (checking.value || mode.value === 'loading') return
  if (mode.value === 'setup') {
    await submitSetup()
  } else if (mode.value === 'login') {
    await submitPasswordLogin()
  } else if (mode.value === 'apikey') {
    await submitApiKey()
  }
}
</script>

<template>
  <section class="gate-page">
    <div class="gate-copy">
      <span class="eyebrow mono">{{ t('adminGate.eyebrow') }}</span>
      <h1>{{ pageHeading }}</h1>
      <p>{{ t('adminGate.desc') }}</p>
      <div class="gate-note">
        <span class="note-badge mono" aria-hidden="true">!</span>
        <span>{{ t('adminGate.note') }}</span>
      </div>
    </div>

    <form class="gate-card" @submit.prevent="handleSubmit">
      <div class="card-head">
        <span class="lock-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
            <rect x="3" y="11" width="18" height="11" rx="2" />
            <path d="M7 11V7a5 5 0 0 1 10 0v4" />
          </svg>
        </span>
        <div>
          <strong>{{ cardHeading }}</strong>
          <small>{{ cardSubheading }}</small>
        </div>
      </div>

      <p v-if="mode === 'loading'" class="status-hint">{{ t('adminGate.loading') }}</p>

      <template v-else-if="statusError && mode !== 'apikey'">
        <p class="error" role="alert">{{ t('adminGate.statusLoadFailed') }}</p>
        <button class="submit" type="button" @click="loadAuthStatus">{{ t('adminGate.retryStatus') }}</button>
        <button type="button" class="mode-switch" @click="switchToApiKey">{{ t('adminGate.switchToApiKey') }}</button>
      </template>

      <template v-else-if="mode === 'setup'">
        <label for="admin-password">{{ t('adminGate.setupPasswordLabel') }}</label>
        <input
          id="admin-password"
          ref="passwordInput"
          v-model="password"
          type="password"
          autocomplete="new-password"
          :placeholder="t('adminGate.setupPasswordPlaceholder', { min: minPasswordLength })"
          :disabled="checking"
          :aria-invalid="Boolean(error && (error.field === 'password' || error.field === 'form'))"
          :aria-describedby="error ? 'admin-gate-error admin-gate-hint' : 'admin-gate-hint'"
          @input="error = null"
        />

        <label for="admin-password-confirm">{{ t('adminGate.confirmPasswordLabel') }}</label>
        <input
          id="admin-password-confirm"
          ref="confirmInput"
          v-model="confirmPassword"
          type="password"
          autocomplete="new-password"
          :placeholder="t('adminGate.confirmPasswordPlaceholder')"
          :disabled="checking"
          :aria-invalid="Boolean(error && error.field === 'confirm')"
          :aria-describedby="error ? 'admin-gate-error admin-gate-hint' : 'admin-gate-hint'"
          @input="error = null"
        />

        <p v-if="error" id="admin-gate-error" class="error" role="alert">{{ error.message }}</p>
        <button class="submit" type="submit" :disabled="checking">
          {{ checking ? t('adminGate.setupSubmitBusy') : t('adminGate.setupSubmitIdle') }}
        </button>
        <small id="admin-gate-hint">{{ t('adminGate.setupHint') }}</small>
        <button type="button" class="mode-switch" @click="switchToApiKey">{{ t('adminGate.switchToApiKey') }}</button>
      </template>

      <template v-else-if="mode === 'login'">
        <label for="admin-password">{{ t('adminGate.passwordLabel') }}</label>
        <input
          id="admin-password"
          ref="passwordInput"
          v-model="password"
          type="password"
          autocomplete="current-password"
          :placeholder="t('adminGate.passwordPlaceholder')"
          :disabled="checking"
          :aria-invalid="Boolean(error && (error.field === 'password' || error.field === 'form'))"
          :aria-describedby="error ? 'admin-gate-error admin-gate-hint' : 'admin-gate-hint'"
          @input="error = null"
        />

        <p v-if="error" id="admin-gate-error" class="error" role="alert">{{ error.message }}</p>
        <button class="submit" type="submit" :disabled="checking">
          {{ checking ? t('adminGate.loginSubmitBusy') : t('adminGate.loginSubmitIdle') }}
        </button>
        <small id="admin-gate-hint">{{ t('adminGate.loginHint') }}</small>
        <button type="button" class="mode-switch" @click="switchToApiKey">{{ t('adminGate.switchToApiKey') }}</button>
      </template>

      <template v-else>
        <label for="admin-token">{{ t('adminGate.tokenLabel') }}</label>
        <input
          id="admin-token"
          ref="tokenInput"
          v-model="token"
          type="password"
          autocomplete="off"
          :placeholder="t('adminGate.tokenPlaceholder')"
          :disabled="checking"
          :aria-invalid="Boolean(error && (error.field === 'token' || error.field === 'form'))"
          :aria-describedby="error ? 'admin-token-error admin-token-hint' : 'admin-token-hint'"
          @input="error = null"
        />
        <p v-if="error" id="admin-token-error" class="error" role="alert">{{ error.message }}</p>
        <button class="submit" type="submit" :disabled="checking">
          {{ checking ? t('adminGate.submitBusy') : t('adminGate.submitIdle') }}
        </button>
        <small id="admin-token-hint">{{ t('adminGate.hint') }}</small>
        <button type="button" class="mode-switch" @click="switchBackToPassword">{{ t('adminGate.switchToPassword') }}</button>
      </template>
    </form>
  </section>
</template>

<style scoped>
:global(.page-content:has(.gate-page)) {
  background-image: var(--color-aurora);
  background-repeat: no-repeat;
}

.gate-page {
  display: grid;
  grid-template-columns: minmax(280px, 1.15fr) minmax(320px, 390px);
  gap: clamp(24px, 3vw, 44px);
  align-items: center;
  min-height: 64vh;
  max-width: 980px;
  margin: 0 auto;
  padding: 24px 0;
}

.eyebrow {
  display: inline-flex;
  padding: 3px 10px;
  border: 1px solid var(--color-brand-border);
  border-radius: var(--radius-pill);
  background: var(--color-brand-soft);
  color: var(--color-brand);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.1em;
}

h1 {
  margin: 14px 0 12px;
  font-size: clamp(24px, 2.4vw, 34px);
  line-height: 1.25;
  text-wrap: balance;
  font-weight: 700;
  letter-spacing: -0.025em;
  color: var(--color-ink);
}

.gate-copy p {
  margin: 0;
  max-width: 540px;
  color: var(--color-ink-secondary);
  font-size: 14.5px;
  line-height: 1.75;
}

.gate-note {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-top: 22px;
  max-width: 540px;
  padding: 13px 15px;
  border: 1px solid var(--color-amber-border);
  border-radius: 12px;
  color: var(--color-ink-secondary);
  background: var(--color-amber-soft);
  font-size: 13px;
  line-height: 1.6;
}

.note-badge {
  display: grid;
  place-items: center;
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--color-amber);
  color: #ffffff;
  font-size: 11px;
  font-weight: 800;
}

.gate-card {
  display: grid;
  gap: 12px;
  padding: 26px;
  border: 1px solid var(--color-line-strong);
  border-radius: 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-floating);
}

.card-head {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-bottom: 14px;
  margin-bottom: 2px;
  border-bottom: 1px solid var(--color-line);
}

.lock-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  border-radius: 11px;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
  color: #ffffff;
}

.lock-icon svg {
  width: 18px;
  height: 18px;
}

.card-head strong {
  display: block;
  color: var(--color-ink);
  font-size: 15px;
}

.card-head small {
  display: block;
  margin-top: 2px;
  color: var(--color-muted);
  font-size: 11.5px;
}

.status-hint {
  margin: 12px 0;
  color: var(--color-ink-secondary);
  font-size: 13px;
}

.gate-card label {
  color: var(--color-ink);
  font-size: 13px;
  font-weight: 600;
}

input {
  width: 100%;
  min-height: 42px;
  padding: 0 13px;
  border: 1px solid var(--color-line-strong);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
  color: var(--color-ink);
  font-size: 14px;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
}

input:focus {
  outline: none;
  border-color: var(--color-brand);
  background: var(--color-surface);
  box-shadow: 0 0 0 3px var(--color-focus);
}

.submit {
  min-height: 42px;
  padding: 0 18px;
  border: 0;
  border-radius: var(--radius-control);
  color: #ffffff;
  background: var(--color-brand-gradient);
  box-shadow: var(--color-brand-glow);
  font-size: 13.5px;
  font-weight: 600;
  transition: filter 0.15s ease, transform 0.15s ease;
}

.submit:enabled:hover {
  filter: brightness(1.06);
  transform: translateY(-1px);
}

.submit:disabled {
  opacity: 0.6;
  cursor: wait;
}

.gate-card > small {
  color: var(--color-muted);
  font-size: 12px;
  line-height: 1.5;
}

.mode-switch {
  justify-self: start;
  padding: 4px 0 0;
  border: 0;
  background: transparent;
  color: var(--color-brand);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.mode-switch:hover {
  text-decoration: underline;
}

.error {
  margin: 0;
  padding: 9px 11px;
  border: 1px solid var(--color-danger-border);
  border-radius: var(--radius-control);
  background: var(--color-danger-soft);
  color: var(--color-danger);
  font-size: 12.5px;
  font-weight: 600;
}

@media (max-width: 980px) {
  .gate-page {
    grid-template-columns: 1fr;
    gap: 24px;
    max-width: 520px;
    min-height: 0;
    padding-top: 8px;
  }
}
</style>
