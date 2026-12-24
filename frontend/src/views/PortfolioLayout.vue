<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { message } from 'ant-design-vue'
import {
  AimOutlined,
  BarChartOutlined,
  CheckOutlined,
  DashboardOutlined,
  DownOutlined,
  HistoryOutlined,
  LineChartOutlined,
  MenuOutlined,
  FileTextOutlined,
  ReadOutlined,
  SwapOutlined,
  WalletOutlined,
} from '@ant-design/icons-vue'
import SummaryCards from '@/components/SummaryCards.vue'
import { usePortfolioStore } from '@/stores/portfolio'
import { useAuthStore } from '@/stores/auth'
import { useTheme } from '@/composables/useTheme'
import { refreshMarket } from '@/api/portfolio'
import { isCnLunch, isMarketOpen } from '@/utils/marketHours'

const store = usePortfolioStore()
const auth = useAuthStore()
const { isDark, toggleTheme } = useTheme()
const route = useRoute()
const router = useRouter()
const logoutBusy = ref(false)
const mobileMenuOpen = ref(false)
const refreshVersion = ref(0)
const QUOTE_REFRESH_MS = 10_000
let quoteTimer
let menuBreakpoint
let quotePollBusy = false
let active = true

async function pollQuotes() {
  if (quotePollBusy || !active || !auth.authenticated) return
  if (!isMarketOpen(store.market)) {
    if (store.market === 'cn' && isCnLunch()) store.bumpQuoteTick()
    return
  }
  quotePollBusy = true
  try {
    await refreshMarket(true)
    if (!active || !auth.authenticated) return
    await store.loadSummary({ silent: true })
    if (active && auth.authenticated) store.bumpQuoteTick()
  } catch {
    // The next interval retries while the session is still open.
  } finally {
    quotePollBusy = false
  }
}

const markets = [
  { id: 'us', label: '美股', short: '美' },
  { id: 'cn', label: 'A股', short: 'A' },
  { id: 'hk', label: '港股', short: '港' },
]

const menuItems = [
  { id: 'overview', label: '概览', icon: DashboardOutlined },
  { id: 'stats', label: '统计', icon: BarChartOutlined },
  { id: 'holdings', label: '持股', icon: WalletOutlined },
  { id: 'review', label: '复盘', icon: HistoryOutlined },
  { id: 'reports', label: '日报', icon: FileTextOutlined },
  { id: 'strategy', label: '策略', icon: AimOutlined },
  { id: 'trades', label: '交易', icon: SwapOutlined },
  { id: 'analysis', label: '分析', icon: LineChartOutlined },
  { id: 'research', label: '资讯研究', icon: ReadOutlined },
]

const selectedMenuKeys = computed(() => menuItems.some((item) => item.id === route.name) ? [route.name] : [])
const activeMenuLabel = computed(() => menuItems.find((item) => item.id === route.name)?.label || '菜单')

function closeMobileMenu() {
  mobileMenuOpen.value = false
}

function navigateMenu({ key }) {
  closeMobileMenu()
  if (key !== route.name) router.push({ name: key })
}

watch(() => route.name, closeMobileMenu)

async function switchMarket(id) {
  if (id === store.market || !auth.authenticated) return
  store.setMarket(id)
  if (isMarketOpen(id)) await refreshQuotes()
  else {
    refreshVersion.value += 1
    await store.loadSummary().catch(() => {})
  }
}

async function refreshQuotes() {
  if (!active || !auth.authenticated) return
  try {
    await refreshMarket(false)
  } catch {
    if (!active || !auth.authenticated) return
  }
  if (!active || !auth.authenticated) return
  await store.loadSummary().catch(() => {})
  if (active && auth.authenticated) refreshVersion.value += 1
}

async function signOut() {
  if (logoutBusy.value) return
  logoutBusy.value = true
  try {
    await auth.logout()
    await router.replace({ name: 'login' })
  } catch (error) {
    const detail = error?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : '退出失败，请重试。')
  } finally {
    logoutBusy.value = false
  }
}

onMounted(() => {
  menuBreakpoint = window.matchMedia('(max-width: 560px)')
  menuBreakpoint.addEventListener('change', closeMobileMenu)
  if (isMarketOpen(store.market)) refreshQuotes()
  else store.loadSummary().catch(() => {})
  quoteTimer = window.setInterval(pollQuotes, QUOTE_REFRESH_MS)
})
onUnmounted(() => {
  active = false
  menuBreakpoint?.removeEventListener('change', closeMobileMenu)
  if (!quoteTimer) return
  window.clearInterval(quoteTimer)
  quoteTimer = undefined
})
</script>

<template>
  <div class="page">
    <div class="sticky-top">
      <div class="top-bar">
        <nav class="top-menu" aria-label="主菜单">
          <a-menu class="desktop-menu" mode="horizontal" :selected-keys="selectedMenuKeys" @click="navigateMenu">
            <a-menu-item v-for="item in menuItems" :key="item.id">{{ item.label }}</a-menu-item>
          </a-menu>
          <a-dropdown
            v-model:open="mobileMenuOpen"
            :trigger="['click']"
            placement="bottomLeft"
            overlay-class-name="mobile-menu-dropdown"
          >
            <button
              type="button"
              class="mobile-menu-trigger"
              aria-haspopup="menu"
              :aria-expanded="mobileMenuOpen"
              :aria-label="`主菜单，当前${activeMenuLabel}`"
            >
              <MenuOutlined aria-hidden="true" />
              <span class="mobile-menu-label">{{ activeMenuLabel }}</span>
              <DownOutlined class="mobile-menu-caret" aria-hidden="true" />
            </button>
            <template #overlay>
              <a-menu class="mobile-menu-options" :selected-keys="selectedMenuKeys" @click="navigateMenu">
                <a-menu-item
                  v-for="item in menuItems"
                  :key="item.id"
                  :aria-current="item.id === route.name ? 'page' : undefined"
                >
                  <span class="mobile-menu-option">
                    <component :is="item.icon" class="mobile-menu-option-icon" aria-hidden="true" />
                    <span class="mobile-menu-option-label">{{ item.label }}</span>
                    <CheckOutlined v-if="item.id === route.name" class="mobile-menu-check" aria-hidden="true" />
                  </span>
                </a-menu-item>
              </a-menu>
            </template>
          </a-dropdown>
        </nav>
        <div class="top-controls">
          <div class="market-switch" role="tablist" aria-label="市场">
          <button
            v-for="item in markets"
            :key="item.id"
            type="button"
            role="tab"
            :aria-label="item.label"
            :aria-selected="store.market === item.id"
            :class="{ active: store.market === item.id }"
            @click="switchMarket(item.id)"
          >
            <span class="market-label">{{ item.label }}</span>
            <span class="market-short" aria-hidden="true">{{ item.short }}</span>
          </button>
          </div>
        <button
          type="button"
          class="theme-toggle"
          :aria-pressed="isDark"
          :aria-label="isDark ? '切换浅色主题' : '切换深色主题'"
          :title="isDark ? '切换浅色主题' : '切换深色主题'"
          @click="toggleTheme"
        >
          <svg v-if="isDark" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="4" />
            <path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.1 5.1l1.6 1.6M17.3 17.3l1.6 1.6M18.9 5.1l-1.6 1.6M6.7 17.3l-1.6 1.6" />
          </svg>
          <svg v-else viewBox="0 0 24 24" aria-hidden="true">
            <path d="M16.5 13.2A6.2 6.2 0 0 1 10.8 5 6.4 6.4 0 1 0 16.5 13.2z" />
          </svg>
        </button>
        <button
          type="button"
          class="theme-toggle"
          aria-label="退出登录"
          title="退出登录"
          :disabled="logoutBusy"
          @click="signOut"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M10 4H5v16h5M14 8l4 4-4 4M8 12h10" />
          </svg>
        </button>
        </div>
      </div>
    </div>

    <SummaryCards
      v-if="route.name === 'overview'"
      :summary="store.summary"
      :loading="store.loading"
      :amounts-visible="store.amountsVisible"
      @toggle-amounts="store.toggleAmounts"
    />

    <div class="main-panel">
      <router-view :key="`${store.market}-${refreshVersion}`" @changed="store.loadSummary()" />
    </div>
  </div>
</template>

<style scoped>
.sticky-top {
  position: sticky;
  top: 0;
  z-index: 30;
  margin-inline: -20px;
  padding-inline: 20px;
  background: var(--sticky);
  backdrop-filter: blur(10px);
}

.top-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 56px;
  padding-block: 8px;
  border-bottom: 1px solid var(--border);
  margin-bottom: 12px;
}

.top-menu {
  display: flex;
  align-items: center;
  flex: 1;
  min-width: 0;
}

.desktop-menu {
  flex: 1;
  min-width: 0;
  line-height: 40px;
  border-bottom: 0;
  background: transparent;
  font-weight: 600;
}

.desktop-menu :deep(.ant-menu-item),
.desktop-menu :deep(.ant-menu-submenu) {
  padding-inline: 14px;
}

.mobile-menu-trigger {
  display: none;
  align-items: center;
  justify-content: center;
  gap: 8px;
  max-width: 100%;
  height: 40px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  touch-action: manipulation;
  transition: background 0.18s ease, border-color 0.18s ease, color 0.18s ease;
}

.mobile-menu-trigger[aria-expanded='true'] {
  border-color: color-mix(in srgb, var(--green) 40%, var(--border));
  background: color-mix(in srgb, var(--green) 8%, var(--panel));
  color: color-mix(in srgb, var(--green) 72%, var(--text));
}

.mobile-menu-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.mobile-menu-caret {
  margin-left: 2px;
  color: var(--muted);
  font-size: 10px;
  transition: transform 0.18s ease;
}

.mobile-menu-trigger[aria-expanded='true'] .mobile-menu-caret {
  color: inherit;
  transform: rotate(180deg);
}

:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu) {
  width: 216px;
  max-width: calc(100vw - 24px);
  max-height: calc(100dvh - 100px - env(safe-area-inset-bottom, 0px));
  padding: 6px;
  overflow-x: hidden;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  color: var(--text);
  box-shadow: 0 12px 32px rgba(19, 23, 34, 0.14), 0 3px 8px rgba(19, 23, 34, 0.06);
  overscroll-behavior: contain;
  scrollbar-width: thin;
  scrollbar-color: var(--border) transparent;
}

:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu .ant-dropdown-menu-item) {
  min-height: 44px;
  margin: 2px 0;
  padding: 8px 10px;
  border-radius: 9px;
  color: var(--text);
  font-size: 14px;
  line-height: 24px;
  touch-action: manipulation;
}

:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu .ant-dropdown-menu-item:hover),
:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu .ant-dropdown-menu-item-active) {
  background: var(--chip);
}

:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu .ant-dropdown-menu-item-selected),
:global(.mobile-menu-dropdown.ant-dropdown .ant-dropdown-menu .ant-dropdown-menu-item-selected:hover) {
  background: color-mix(in srgb, var(--green) 12%, var(--panel));
  color: color-mix(in srgb, var(--green) 72%, var(--text));
  font-weight: 600;
}

.mobile-menu-option {
  display: flex;
  align-items: center;
  gap: 12px;
}

.mobile-menu-option-icon {
  flex: none;
  color: var(--muted);
  font-size: 17px;
}

.mobile-menu-option-label {
  flex: 1;
}

.mobile-menu-check {
  flex: none;
  font-size: 14px;
}

:global(.mobile-menu-dropdown .ant-dropdown-menu-item-selected .mobile-menu-option-icon) {
  color: inherit;
}

@media (prefers-reduced-motion: reduce) {
  .mobile-menu-trigger,
  .mobile-menu-caret {
    transition: none;
  }
}

.top-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}

.market-short {
  display: none;
}

.market-switch {
  display: flex;
  gap: 6px;
  width: fit-content;
  margin: 0;
  padding: 4px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--chip);
}

.market-switch button {
  min-width: 54px;
  height: 32px;
  padding: 0 12px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--muted);
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}

.market-switch button.active {
  background: var(--panel);
  color: #14977d;
  box-shadow: 0 1px 2px rgba(36, 48, 71, 0.08);
}

.theme-toggle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  flex: none;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--chip);
  color: var(--text);
  cursor: pointer;
}

.theme-toggle svg {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.main-panel {
  width: 100%;
  max-width: none;
  max-height: none;
  padding-top: 16px;
}

@media (max-width: 800px) {
  .page-header h1 {
    font-size: 17px;
  }

  .sticky-top {
    margin-inline: calc(-1 * max(16px, env(safe-area-inset-left)))
      calc(-1 * max(16px, env(safe-area-inset-right)));
    padding-inline: max(16px, env(safe-area-inset-left)) max(16px, env(safe-area-inset-right));
  }
}

@media (max-width: 560px) {
  .top-bar {
    gap: 8px;
  }

  .top-controls {
    gap: 6px;
  }

  .desktop-menu {
    display: none;
  }

  .mobile-menu-trigger {
    display: inline-flex;
  }

  .market-switch {
    gap: 2px;
    padding: 3px;
  }

  .market-switch button {
    min-width: 28px;
    padding: 0 7px;
    font-size: 13px;
  }

  .market-label {
    display: none;
  }

  .market-short {
    display: inline;
  }

  .theme-toggle {
    width: 32px;
    height: 32px;
  }

  .page-header {
    margin-bottom: 12px;
  }

  .sticky-top {
    margin-inline: calc(-1 * max(12px, env(safe-area-inset-left)))
      calc(-1 * max(12px, env(safe-area-inset-right)));
    padding-inline: max(12px, env(safe-area-inset-left)) max(12px, env(safe-area-inset-right));
  }
}
</style>
