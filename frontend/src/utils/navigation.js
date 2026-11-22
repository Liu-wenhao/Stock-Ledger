export function safeReturnPath(value) {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//')) return '/overview'
  if (/[\\\u0000-\u001f]/.test(value) || /^\/login(?:[/?#]|$)/.test(value)) return '/overview'
  return value
}
