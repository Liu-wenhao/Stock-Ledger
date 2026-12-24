import http from './http'

export const fetchReports = () => http.get('/api/reports').then((response) => response.data)

export const fetchReport = (reportDate) =>
  http.get(`/api/reports/${reportDate}`).then((response) => response.data)

export const generateReport = () =>
  http.post('/api/reports/generate', null, { timeout: 200000 }).then((response) => response.data)
