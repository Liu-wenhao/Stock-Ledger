<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRightOutlined, LineChartOutlined, LockOutlined, SafetyCertificateOutlined, UserOutlined } from '@ant-design/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useTheme } from '@/composables/useTheme'
import { safeReturnPath } from '@/utils/navigation'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const { isDark, toggleTheme } = useTheme()
const username = ref('')
const password = ref('')
const submitting = ref(false)
const checking = ref(false)
const loginError = ref('')
const errorText = computed(() => loginError.value || auth.statusError)

async function submit() {
  if (submitting.value || !username.value.trim() || !password.value) return
  submitting.value = true
  loginError.value = ''
  try {
    await auth.login(username.value.trim(), password.value)
    if (auth.authenticated) await router.replace(safeReturnPath(route.query.redirect))
  } catch (error) {
    const detail = error?.response?.data?.detail
    loginError.value = typeof detail === 'string' ? detail : error.message || '登录失败，请重试。'
  } finally {
    password.value = ''
    submitting.value = false
  }
}

async function recheck() {
  checking.value = true
  loginError.value = ''
  try {
    if (await auth.checkSession({ force: true })) await router.replace(safeReturnPath(route.query.redirect))
  } finally {
    checking.value = false
  }
}
</script>

<template>
  <main class="login-page" :class="{ 'is-dark': isDark }">
    <div class="login-ambient" aria-hidden="true">
      <div class="login-blob login-blob-purple"></div>
      <div class="login-blob login-blob-pink"></div>
      <div class="login-blob login-blob-blue"></div>
    </div>
    <div class="login-grain" aria-hidden="true"></div>

    <section class="login-card" aria-labelledby="login-title">
      <aside class="login-brand" aria-label="股票账本介绍">
        <div class="login-orbit" aria-hidden="true"><i></i></div>
        <div class="login-logo">
          <span class="login-mark" aria-hidden="true"><LineChartOutlined /></span>
          <span>股票账本</span>
        </div>

        <div class="login-hero">
          <h2>让每一笔投资<br />都从<em>清晰记录</em>开始</h2>
          <p>把持仓、收益与每一次交易串联起来，让投资决策有记录，策略复盘有依据。</p>
          <div class="login-features">
            <div><strong>多市场</strong><span>美股 · A股 · 港股</span></div>
            <div><strong>全记录</strong><span>持仓 · 交易 · 收益</span></div>
            <div><strong>可复盘</strong><span>策略 · 回测 · 验证</span></div>
          </div>
          <div class="login-insight">
            <span class="login-insight-icon" aria-hidden="true"><LineChartOutlined /></span>
            <div>
              <p>每一笔交易，都是下一次决策的参考。</p>
              <small>用记录沉淀判断，用复盘持续改进。</small>
            </div>
          </div>
        </div>
      </aside>

      <div class="login-panel">
        <div class="login-topline">
          <div>
            <h1 id="login-title">欢迎回来 <span class="login-wave" aria-hidden="true">👋</span></h1>
            <p class="login-description">登录以继续你的投资账本</p>
          </div>
          <button
            type="button"
            class="login-theme"
            :aria-label="isDark ? '切换浅色主题' : '切换深色主题'"
            :title="isDark ? '切换浅色主题' : '切换深色主题'"
            @click="toggleTheme"
          >
            <svg v-if="isDark" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
              <circle cx="12" cy="12" r="4" />
              <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
            </svg>
            <svg v-else width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z" />
            </svg>
          </button>
        </div>

        <div class="login-method"><LockOutlined aria-hidden="true" /><span>账号密码登录</span></div>
        <a-alert v-if="errorText" id="login-feedback" type="error" :message="errorText" show-icon class="login-alert" />
        <a-alert
          v-else-if="route.query.expired === '1'"
          id="login-feedback"
          type="info"
          message="登录已过期，请重新登录。"
          show-icon
          class="login-alert"
        />
        <div v-if="!auth.configured && !auth.statusError" class="setup-notice">
          <p>尚未设置登录账号。请在本机 backend 目录运行：</p>
          <code>python scripts/setup_login.py</code>
          <p>在终端隐藏输入密码，完成后重新检查。</p>
        </div>
        <form v-if="auth.configured && !auth.statusError" class="login-form" :aria-busy="submitting" @submit.prevent="submit">
          <div class="login-field">
            <label for="login-username" class="login-label">账号</label>
            <a-input
              id="login-username"
              v-model:value="username"
              class="login-control"
              name="username"
              autocomplete="username"
              autocapitalize="none"
              :spellcheck="false"
              placeholder="登录账号"
              :aria-describedby="errorText ? 'login-feedback' : undefined"
              :maxlength="64"
              :disabled="submitting"
              size="large"
              required
              autofocus
            >
              <template #prefix><UserOutlined aria-hidden="true" /></template>
            </a-input>
          </div>
          <div class="login-field">
            <label for="login-password" class="login-label">密码</label>
            <a-input-password
              id="login-password"
              v-model:value="password"
              class="login-control"
              name="password"
              autocomplete="current-password"
              placeholder="登录密码"
              :aria-describedby="errorText ? 'login-feedback' : undefined"
              :maxlength="1024"
              :disabled="submitting"
              size="large"
              required
            >
              <template #prefix><LockOutlined aria-hidden="true" /></template>
            </a-input-password>
          </div>
          <p class="login-form-hint">使用本机设置的账本账号与密码</p>
          <a-button type="primary" html-type="submit" size="large" block :loading="submitting" class="login-submit">
            <span>{{ submitting ? '正在登录…' : '登录账本' }}</span>
            <ArrowRightOutlined v-if="!submitting" aria-hidden="true" />
          </a-button>
        </form>
        <a-button v-else block size="large" :loading="checking" class="login-submit" @click="recheck">重新检查</a-button>

        <div class="login-security"><SafetyCertificateOutlined aria-hidden="true" /><span>登录保护 · 私密访问</span></div>
        <p class="login-footer">登录后查看投资组合与交易记录<br />让记录成为投资的长期陪伴</p>
      </div>
    </section>
  </main>
</template>

<style scoped>
.login-page {
  --login-brand: #6b5cff;
  --login-ink: #0b0b14;
  --login-secondary: #55546b;
  --login-muted: #727189;
  --login-surface: #ffffff;
  --login-surface-soft: #f6f5fb;
  --login-line: #e6e4f0;
  --login-bg: #f3f2fa;
  --login-glass: rgba(255, 255, 255, 0.72);
  --login-glass-line: rgba(255, 255, 255, 0.55);
  --login-panel-tint: rgba(255, 255, 255, 0.28);
  --login-shadow: 0 32px 64px -24px rgba(35, 20, 90, 0.28);
  position: relative;
  isolation: isolate;
  display: grid;
  place-items: center;
  min-height: 100dvh;
  padding: clamp(16px, 4vw, 48px);
  overflow: hidden;
  color: var(--login-ink);
  background: var(--login-bg);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
  -webkit-font-smoothing: antialiased;
}

.login-page.is-dark {
  --login-ink: #f2f1fa;
  --login-secondary: #b6b4ce;
  --login-muted: #a3a0b9;
  --login-surface: #14141f;
  --login-surface-soft: #1b1b28;
  --login-line: #2b2b3d;
  --login-bg: #08080f;
  --login-glass: rgba(24, 24, 38, 0.62);
  --login-glass-line: rgba(255, 255, 255, 0.09);
  --login-panel-tint: rgba(255, 255, 255, 0.03);
  --login-shadow: 0 32px 64px -24px rgba(0, 0, 0, 0.7);
}

.login-ambient,
.login-grain {
  position: absolute;
  inset: 0;
  overflow: hidden;
  pointer-events: none;
}

.login-blob {
  position: absolute;
  border-radius: 50%;
  filter: blur(84px);
}

.login-blob-purple {
  top: -14vmax;
  left: -12vmax;
  width: 46vmax;
  height: 46vmax;
  opacity: 0.55;
  background: radial-gradient(circle at 30% 30%, #7c5cff, #3b1ed6 70%);
  animation: login-drift-purple 22s ease-in-out infinite alternate;
}

.login-blob-pink {
  top: -6vmax;
  right: -10vmax;
  width: 40vmax;
  height: 40vmax;
  opacity: 0.42;
  background: radial-gradient(circle at 60% 40%, #ff5c8a, #b45cff 72%);
  animation: login-drift-pink 26s ease-in-out infinite alternate;
}

.login-blob-blue {
  right: 8vmax;
  bottom: -18vmax;
  width: 38vmax;
  height: 38vmax;
  opacity: 0.34;
  background: radial-gradient(circle at 50% 50%, #22d3ee, #2e6bff 74%);
  animation: login-drift-blue 30s ease-in-out infinite alternate;
}

.login-grain {
  opacity: 0.22;
  mix-blend-mode: overlay;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='noise'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3'/%3E%3C/filter%3E%3Crect width='140' height='140' filter='url(%23noise)' opacity='.5'/%3E%3C/svg%3E");
}

.login-card {
  position: relative;
  display: grid;
  grid-template-columns: 1.06fr 0.94fr;
  width: min(100%, 1180px);
  min-height: min(660px, calc(100dvh - 96px));
  overflow: hidden;
  border: 1px solid var(--login-glass-line);
  border-radius: 32px;
  background: var(--login-glass);
  box-shadow: var(--login-shadow);
  backdrop-filter: blur(28px) saturate(180%);
  -webkit-backdrop-filter: blur(28px) saturate(180%);
}

.login-brand {
  position: relative;
  isolation: isolate;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-width: 0;
  padding: clamp(28px, 3.4vw, 44px);
  overflow: hidden;
  color: #ffffff;
  background: linear-gradient(135deg, #4b2ed6 0%, #7a3be8 42%, #c23f8f 100%);
}

.login-brand::before {
  position: absolute;
  z-index: -1;
  inset: 0;
  content: '';
  background:
    radial-gradient(70% 50% at 85% 8%, rgba(34, 211, 238, 0.5), transparent 60%),
    radial-gradient(60% 45% at 6% 96%, rgba(255, 92, 138, 0.45), transparent 62%);
}

.login-orbit {
  position: absolute;
  z-index: -1;
  top: -14%;
  right: -18%;
  width: 74%;
  aspect-ratio: 1;
  border: 1px solid rgba(255, 255, 255, 0.22);
  border-radius: 50%;
  animation: login-orbit-spin 34s linear infinite;
}

.login-orbit::after {
  position: absolute;
  inset: 18%;
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 50%;
  content: '';
}

.login-orbit i {
  position: absolute;
  top: 6%;
  left: 50%;
  width: 10px;
  height: 10px;
  margin-left: -5px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 0 18px 4px rgba(255, 255, 255, 0.75);
}

.login-logo {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 19px;
  font-weight: 700;
  letter-spacing: 0.2px;
}

.login-mark {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid rgba(255, 255, 255, 0.32);
  border-radius: 11px;
  background: rgba(255, 255, 255, 0.18);
  font-size: 18px;
}

.login-hero {
  margin-top: auto;
  padding-top: 34px;
}

.login-hero h2 {
  margin: 0 0 16px;
  color: #ffffff;
  font-size: clamp(28px, 3.1vw, 40px);
  font-weight: 700;
  line-height: 1.25;
  letter-spacing: -0.02em;
}

.login-hero em {
  color: transparent;
  background: linear-gradient(90deg, #ffe47a, #7df9ff 60%, #ffb3d1);
  background-clip: text;
  -webkit-background-clip: text;
  font-style: normal;
}

.login-hero > p {
  max-width: 34ch;
  margin: 0;
  color: rgba(255, 255, 255, 0.85);
  font-size: 15px;
  line-height: 1.7;
}

.login-features {
  display: flex;
  flex-wrap: wrap;
  gap: 26px;
  margin-top: 28px;
}

.login-features strong,
.login-features span {
  display: block;
}

.login-features strong {
  font-size: 22px;
  line-height: 1.5;
}

.login-features span {
  color: rgba(255, 255, 255, 0.8);
  font-size: 12px;
}

.login-insight {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-top: 28px;
  padding: 16px 18px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.12);
}

.login-insight-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  color: #29164b;
  background: linear-gradient(135deg, #7df9ff, #ffe47a);
  font-size: 17px;
}

.login-insight p {
  margin: 0 0 4px;
  color: #ffffff;
  font-size: 13px;
  line-height: 1.6;
}

.login-insight small {
  color: rgba(255, 255, 255, 0.75);
  font-size: 12px;
}

.login-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
  padding: clamp(26px, 3vw, 46px);
  background: linear-gradient(180deg, var(--login-panel-tint), transparent);
}

.login-topline {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 30px;
}

h1 {
  margin: 0;
  color: var(--login-ink);
  font-size: clamp(23px, 2.3vw, 28px);
  font-weight: 700;
  line-height: 1.4;
  letter-spacing: -0.02em;
}

.login-wave {
  display: inline-block;
  margin-left: 4px;
  font-size: 0.85em;
}

.login-description {
  margin: 7px 0 0;
  color: var(--login-muted);
  font-size: 14px;
  line-height: 1.6;
}

.login-theme {
  display: grid;
  flex: none;
  place-items: center;
  width: 40px;
  height: 40px;
  padding: 0;
  border: 1px solid var(--login-line);
  border-radius: 12px;
  color: var(--login-secondary);
  background: var(--login-surface-soft);
  cursor: pointer;
  transition: color 0.16s, transform 0.16s, box-shadow 0.16s;
}

.login-theme:hover {
  transform: translateY(-1px);
  color: var(--login-ink);
  box-shadow: 0 8px 24px -8px rgba(35, 20, 90, 0.18);
}

.login-theme:focus-visible,
.login-submit:focus-visible {
  outline-color: var(--login-brand);
  outline-offset: 4px;
}

.login-method {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 46px;
  margin-bottom: 18px;
  border: 1px solid var(--login-line);
  border-radius: 13px;
  color: var(--login-secondary);
  background: var(--login-surface-soft);
  font-size: 13px;
  font-weight: 600;
}

.login-form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.login-field {
  position: relative;
}

.login-label {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
}

.login-form :deep(.login-control.ant-input-affix-wrapper) {
  height: 52px;
  padding: 0 16px;
  border: 1px solid var(--login-line);
  border-radius: 14px;
  color: var(--login-ink);
  background: var(--login-surface);
  box-shadow: 0 1px 2px rgba(11, 11, 20, 0.06);
  transition: border-color 0.16s, box-shadow 0.16s;
}

.login-form :deep(.login-control.ant-input-affix-wrapper:not(.ant-input-affix-wrapper-disabled):hover) {
  border-color: var(--login-brand);
}

.login-form :deep(.login-control.ant-input-affix-wrapper-focused) {
  border-color: var(--login-brand);
  box-shadow: 0 0 0 4px rgba(107, 92, 255, 0.16);
}

.login-form :deep(.login-control .ant-input) {
  padding: 0;
  color: var(--login-ink);
  background: transparent;
  font-family: inherit;
  font-size: 15px;
}

.login-form :deep(.ant-input::placeholder) {
  color: var(--login-muted);
}

.login-form :deep(.ant-input-prefix) {
  margin-inline-end: 12px;
  color: var(--login-muted);
  font-size: 17px;
}

.login-form :deep(.ant-input-affix-wrapper-focused .ant-input-prefix) {
  color: var(--login-brand);
}

.login-form :deep(.ant-input-password-icon) {
  color: var(--login-muted);
  font-size: 17px;
}

.login-form :deep(.ant-input-affix-wrapper-disabled) {
  opacity: 0.65;
}

.login-form-hint {
  margin: -2px 2px 0;
  color: var(--login-muted);
  font-size: 12px;
  line-height: 1.6;
}

.setup-notice {
  padding: 16px;
  border: 1px solid var(--login-line);
  border-radius: 14px;
  color: var(--login-secondary);
  background: var(--login-surface-soft);
  font-size: 13px;
  line-height: 1.7;
}

.login-alert,
.setup-notice {
  margin-bottom: 18px;
}

.login-alert {
  border-radius: 12px;
  overflow-wrap: anywhere;
}

.setup-notice p {
  margin: 0 0 10px;
}

.setup-notice p:last-child {
  margin: 10px 0 0;
}

.setup-notice code {
  display: block;
  padding: 10px 12px;
  overflow-wrap: anywhere;
  border: 1px solid var(--login-line);
  border-radius: 9px;
  color: var(--login-ink);
  background: var(--login-surface);
}

.login-submit.ant-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  height: 52px;
  padding: 0 20px;
  border: 0;
  border-radius: 14px;
  color: #ffffff;
  background: linear-gradient(100deg, #6b5cff, #9c45e5 58%, #c74281);
  background-size: 180% 100%;
  box-shadow: 0 12px 28px -12px rgba(107, 92, 255, 0.7);
  font-family: inherit;
  font-size: 16px;
  font-weight: 700;
  transition: background-position 0.28s, transform 0.16s, opacity 0.16s;
}

.login-submit.ant-btn:not(:disabled):hover,
.login-submit.ant-btn:not(:disabled):focus-visible {
  color: #ffffff;
  background: linear-gradient(100deg, #6b5cff, #9c45e5 58%, #c74281);
  background-size: 180% 100%;
  background-position: 60% 0;
}

.login-submit.ant-btn:not(:disabled):hover {
  transform: translateY(-1px);
}

.login-submit.ant-btn:not(:disabled):active {
  transform: scale(0.99);
}

.login-submit.ant-btn-loading {
  opacity: 0.85;
}

.login-submit :deep(.anticon + span),
.login-submit :deep(span + .anticon) {
  margin-inline-start: 0;
}

.login-security {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-top: 28px;
  padding-top: 22px;
  border-top: 1px solid var(--login-line);
  color: var(--login-secondary);
  font-size: 13px;
}

.login-security :deep(.anticon) {
  color: var(--login-brand);
  font-size: 16px;
}

.login-footer {
  margin: 12px 0 0;
  color: var(--login-muted);
  font-size: 12px;
  line-height: 1.8;
  text-align: center;
}

@keyframes login-drift-purple {
  to { transform: translate(6vmax, 5vmax) scale(1.12); }
}

@keyframes login-drift-pink {
  to { transform: translate(-7vmax, 6vmax) scale(0.9); }
}

@keyframes login-drift-blue {
  to { transform: translate(-5vmax, -8vmax) scale(1.15); }
}

@keyframes login-orbit-spin {
  to { transform: rotate(360deg); }
}

@media (max-width: 980px) {
  .login-card {
    grid-template-columns: 1fr;
    min-height: 0;
  }

  .login-brand {
    padding: 26px clamp(22px, 5vw, 34px);
  }

  .login-hero {
    padding-top: 24px;
  }

  .login-hero h2 {
    margin-bottom: 0;
    font-size: 28px;
  }

  .login-hero > p,
  .login-insight {
    display: none;
  }

  .login-features {
    gap: 24px;
    margin-top: 18px;
  }

  .login-orbit {
    top: -40%;
    right: -14%;
    width: 52%;
  }

  .login-panel {
    padding: 30px clamp(22px, 5vw, 34px);
  }
}

@media (max-width: 560px) {
  .login-page {
    display: block;
    padding: 0;
  }

  .login-ambient,
  .login-grain {
    display: none;
  }

  .login-card {
    grid-template-rows: auto 1fr;
    width: 100%;
    min-height: 100dvh;
    border: 0;
    border-radius: 0;
    background: transparent;
    box-shadow: none;
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }

  .login-brand {
    padding: calc(24px + env(safe-area-inset-top)) 20px 46px;
  }

  .login-hero {
    padding-top: 30px;
  }

  .login-features,
  .login-orbit {
    display: none;
  }

  .login-panel {
    justify-content: flex-start;
    margin-top: -22px;
    padding: 28px 20px calc(28px + env(safe-area-inset-bottom));
    border-radius: 32px 32px 0 0;
    background: var(--login-bg);
  }

  .login-topline {
    margin-bottom: 26px;
  }

  .login-form :deep(.login-control .ant-input) {
    font-size: 16px;
  }
}

@media (max-height: 680px) and (min-width: 981px) {
  .login-card {
    min-height: 0;
  }

  .login-insight {
    display: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .login-blob,
  .login-orbit {
    animation: none;
  }

  .login-page *,
  .login-form :deep(.ant-input-affix-wrapper) {
    transition: none;
  }
}
</style>
