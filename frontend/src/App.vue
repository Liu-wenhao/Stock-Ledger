<script setup>
import { computed } from 'vue'
import { theme } from 'ant-design-vue'
import { useRoute } from 'vue-router'
import { useTheme } from '@/composables/useTheme'
import { useAuthStore } from '@/stores/auth'

const { isDark } = useTheme()
const auth = useAuthStore()
const route = useRoute()
const themeConfig = computed(() => ({
  algorithm: isDark.value ? theme.darkAlgorithm : theme.defaultAlgorithm,
  token: {
    colorPrimary: '#14977d',
    colorSuccess: '#089981',
    colorError: '#f23645',
    colorBgBase: isDark.value ? '#131722' : '#ffffff',
    colorTextBase: isDark.value ? '#d1d4dc' : '#131722',
    colorBorder: isDark.value ? '#363a45' : '#e0e3eb',
    borderRadius: 8,
    fontFamily: '"Trebuchet MS", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
  },
}))
</script>

<template>
  <a-config-provider :theme="themeConfig">
    <router-view v-slot="{ Component }">
      <component :is="Component" v-if="auth.authenticated || route.name === 'login'" />
      <div v-else class="session-loading" role="status">正在验证登录…</div>
    </router-view>
  </a-config-provider>
</template>

<style>
html,
body,
#app {
  width: 100%;
  max-width: none;
  max-height: none;
}

.session-loading {
  display: grid;
  place-items: center;
  min-height: 100dvh;
  color: var(--muted);
}
</style>
