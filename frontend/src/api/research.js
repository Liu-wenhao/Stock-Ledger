import http from './http'

export const fetchResearchOptions = () => http.get('/api/research/options').then((response) => response.data)
export const fetchResearchRuns = (symbol) => http.get('/api/research/runs', { params: { symbol } }).then((response) => response.data)
export const fetchResearchRun = (runId) => http.get(`/api/research/runs/${encodeURIComponent(runId)}`).then((response) => response.data)
export const startResearch = (payload) => http.post('/api/research/runs', payload).then((response) => response.data)
export const analyzeResearch = (runId) => http.post(`/api/research/runs/${encodeURIComponent(runId)}/analysis`).then((response) => response.data)
export const analyzeTradingAgents = (runId) => http.post(`/api/research/runs/${encodeURIComponent(runId)}/tradingagents`, { confirmed: true }).then((response) => response.data)
