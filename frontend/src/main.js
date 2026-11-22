import { createApp, watch } from 'vue'
import { createPinia } from 'pinia'
import Antd from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import { usePortfolioStore } from './stores/portfolio'
import { onSessionExpired } from './api/http'
import './styles/main.css'

const app = createApp(App)
app.use(createPinia())
const auth = useAuthStore()
const portfolio = usePortfolioStore()
watch(() => auth.authenticated, (authenticated) => {
  if (!authenticated) portfolio.reset()
}, { flush: 'sync' })
onSessionExpired(() => {
  const current = router.currentRoute.value
  if (current.name !== 'login') {
    router.replace({ name: 'login', query: { redirect: current.fullPath, expired: '1' } })
  }
})
app.use(router)
app.use(Antd)
app.mount('#app')
