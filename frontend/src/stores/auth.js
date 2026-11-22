import { defineStore } from 'pinia'
import { ref } from 'vue'
import { fetchSession, login as requestLogin, logout as requestLogout } from '@/api/auth'

export const useAuthStore = defineStore('auth', () => {
  const authenticated = ref(false)
  const configured = ref(false)
  const username = ref('')
  const csrfToken = ref('')
  const checked = ref(false)
  const statusError = ref('')
  const sessionVersion = ref(0)
  let sessionRequest
  let requestController = new AbortController()

  function rotateRequests() {
    requestController.abort()
    requestController = new AbortController()
    sessionVersion.value += 1
  }

  function clearSession() {
    rotateRequests()
    authenticated.value = false
    username.value = ''
    csrfToken.value = ''
    checked.value = false
  }

  function acceptSession(data) {
    if (authenticated.value !== data.authenticated || csrfToken.value !== data.csrf_token) rotateRequests()
    authenticated.value = data.authenticated
    configured.value = data.configured
    username.value = data.username || ''
    csrfToken.value = data.csrf_token || ''
    checked.value = true
    statusError.value = ''
  }

  async function checkSession({ force = false } = {}) {
    if (!force && checked.value) return authenticated.value
    if (sessionRequest) return sessionRequest
    const version = sessionVersion.value
    sessionRequest = fetchSession().then((data) => {
      if (version === sessionVersion.value) acceptSession(data)
      return authenticated.value
    }).catch(() => {
      if (version === sessionVersion.value) {
        clearSession()
        statusError.value = '无法连接登录服务，请检查后端后重试。'
      }
      return false
    }).finally(() => {
      sessionRequest = undefined
    })
    return sessionRequest
  }

  async function login(usernameValue, password) {
    await checkSession({ force: true })
    if (authenticated.value) return
    if (statusError.value) throw new Error(statusError.value)
    const version = sessionVersion.value
    const data = await requestLogin(usernameValue, password, csrfToken.value)
    if (version === sessionVersion.value) acceptSession(data)
  }

  async function logout() {
    try {
      await requestLogout(csrfToken.value)
    } catch (error) {
      if (error?.response?.status !== 401) throw error
    }
    clearSession()
  }

  function requestSignal() {
    return requestController.signal
  }

  return {
    authenticated, configured, username, csrfToken, checked, statusError, sessionVersion,
    checkSession, login, logout, clearSession, requestSignal,
  }
})
