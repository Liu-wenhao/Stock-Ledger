import axios from 'axios'

const authHttp = axios.create({ baseURL: '/', timeout: 15000, withCredentials: true })

export const fetchSession = () => authHttp.get('/api/auth/session').then((response) => response.data)
export const login = (username, password, csrfToken) =>
  authHttp.post('/api/auth/login', { username, password }, {
    headers: { 'X-CSRF-Token': csrfToken },
  }).then((response) => response.data)
export const logout = (csrfToken) =>
  authHttp.post('/api/auth/logout', null, {
    headers: { 'X-CSRF-Token': csrfToken },
  })
