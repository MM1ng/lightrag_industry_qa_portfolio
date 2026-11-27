<script setup lang="ts">
import { nextTick, ref, useTemplateRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiClient, ApiClientError } from '../../api/client'
import { useSessionStore } from '../../app/stores/session'

const token = ref('')
const error = ref<{ message: string; field: boolean } | null>(null)
const tokenInput = useTemplateRef<HTMLInputElement>('tokenInput')
const checking = ref(false)
const session = useSessionStore()
const router = useRouter()
const route = useRoute()

async function enter() {
  if (checking.value) return
  const credential = token.value.trim()
  if (!credential) {
    error.value = { message: '请输入管理员 Bearer 凭据。', field: true }
    await nextTick()
    tokenInput.value?.focus()
    return
  }
  checking.value = true
  error.value = null
  try {
    await new ApiClient('', () => credential).verifyAdminAccess()
    session.enterAdminMode(credential)
    await router.replace(typeof route.query.redirect === 'string' ? route.query.redirect : '/admin/knowledge-bases')
  } catch (cause) {
    const status = cause instanceof ApiClientError ? cause.status : null
    if (status === 401) {
      error.value = { message: '管理员凭据未通过验证，请核对凭据后重试。', field: true }
    } else if (status === 403) {
      error.value = { message: '此凭据没有管理员权限，请使用管理员凭据。', field: true }
    } else {
      error.value = { message: '暂时无法验证凭据，请稍后重试。', field: false }
    }
  } finally {
    checking.value = false
  }
  if (error.value?.field) {
    await nextTick()
    tokenInput.value?.focus()
  }
}
</script>

<template>
  <section class="gate-page">
    <div class="gate-copy">
      <span class="eyebrow mono">PROTECTED OPERATIONS</span>
      <h1>进入管理员控制台</h1>
      <p>管理知识库、文档更新、任务和 Generation 生命周期。管理员凭据只保存在当前页面内存中，刷新页面后需要重新验证。</p>
      <div class="gate-note">
        <span class="note-badge mono" aria-hidden="true">!</span>
        <span>前端入口只是导航保护，所有管理请求仍由 FastAPI 校验 Bearer 权限。</span>
      </div>
    </div>

    <form class="gate-card" @submit.prevent="enter">
      <div class="card-head">
        <span class="lock-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
            <rect x="3" y="11" width="18" height="11" rx="2" />
            <path d="M7 11V7a5 5 0 0 1 10 0v4" />
          </svg>
        </span>
        <div>
          <strong>管理员身份核验</strong>
          <small>Session-scoped Bearer Auth</small>
        </div>
      </div>

      <label for="admin-token">管理员 Bearer 凭据</label>
      <input
        id="admin-token"
        ref="tokenInput"
        v-model="token"
        type="password"
        autocomplete="off"
        placeholder="输入管理员凭据"
        :disabled="checking"
        :aria-invalid="Boolean(error?.field)"
        :aria-describedby="error?.field ? 'admin-token-error admin-token-hint' : 'admin-token-hint'"
        @input="error = null"
      />
      <p v-if="error" id="admin-token-error" class="error" role="alert">{{ error.message }}</p>
      <button class="submit" type="submit" :disabled="checking">{{ checking ? '验证中…' : '验证并进入' }}</button>
      <small id="admin-token-hint">请只输入凭据本身，无需添加 Bearer 前缀。</small>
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
