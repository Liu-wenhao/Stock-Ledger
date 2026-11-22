import axios from 'axios'
import { message } from 'ant-design-vue'
import { useAuthStore } from '@/stores/auth'

let sessionExpiredHandler

export function onSessionExpired(handler) {
  sessionExpiredHandler = handler
}

const http = axios.create({
  baseURL: '/',
  timeout: 60000,
  withCredentials: true,
})

http.interceptors.request.use((config) => {
  const auth = useAuthStore()
  if (!auth.authenticated) throw new axios.CanceledError('请先登录')
  config.sessionVersion = auth.sessionVersion
  config.signal = auth.requestSignal()
  if (!['get', 'head', 'options'].includes(config.method?.toLowerCase())) {
    config.headers.set('X-CSRF-Token', auth.csrfToken)
  }
  const market = localStorage.getItem('ledger-market') || 'us'
  config.params = { ...(config.params || {}), market }
  return config
})

http.interceptors.response.use(
  (res) => {
    const auth = useAuthStore()
    if (!auth.authenticated || res.config.sessionVersion !== auth.sessionVersion) {
      return Promise.reject(new axios.CanceledError('会话已结束'))
    }
    return res
  },
  (err) => {
    if (axios.isCancel(err)) return Promise.reject(err)
    const auth = useAuthStore()
    if (err.config?.sessionVersion !== auth.sessionVersion) {
      return Promise.reject(new axios.CanceledError('会话已结束'))
    }
    if (err?.response?.status === 401) {
      auth.clearSession()
      sessionExpiredHandler?.()
      return Promise.reject(err)
    }
    const msg = err?.response?.data?.detail || err.message || '请求失败'
    message.error(typeof msg === 'string' ? msg : JSON.stringify(msg))
    return Promise.reject(err)
  },
)

export default http
