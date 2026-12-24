function escapeHtml(value) {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function inline(value) {
  return escapeHtml(value).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
}

function isTableRow(line) {
  return line.trim().startsWith('|') && line.trim().endsWith('|')
}

function tableCells(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((cell) => cell.trim())
}

function isDivider(line) {
  return /^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$/.test(line.trim())
}

function toneClass(text) {
  const raw = String(text).replace(/\*/g, '').trim()
  if (/^[+＋]\d/.test(raw)) return ' class="is-up"'
  if (/^[-−－]\d/.test(raw)) return ' class="is-down"'
  return ''
}

function renderTable(lines) {
  const rows = lines.filter((line) => !isDivider(line)).map(tableCells)
  if (!rows.length) return ''
  const head = rows[0]
  const body = rows.slice(1)
  const header = head.map((cell) => `<th>${inline(cell)}</th>`).join('')
  const records = body
    .map((row) => `<tr>${row.map((cell) => `<td${toneClass(cell)}>${inline(cell)}</td>`).join('')}</tr>`)
    .join('')
  const cards = body
    .map((row) => {
      const title = inline(row[0] || '')
      const fields = head.slice(1).map((label, index) => {
        const value = row[index + 1] || ''
        return `<div><dt>${inline(label)}</dt><dd${toneClass(value)}>${inline(value)}</dd></div>`
      }).join('')
      return `<article class="report-card"><h4>${title}</h4><dl>${fields}</dl></article>`
    })
    .join('')
  return `<div class="table-scroll"><table><thead><tr>${header}</tr></thead><tbody>${records}</tbody></table></div><div class="report-cards">${cards}</div>`
}

function sectionClass(title) {
  if (title.includes('操作建议')) return 'report-section is-action'
  if (title.includes('执行摘要')) return 'report-section is-summary'
  if (title.includes('风控')) return 'report-section is-risk'
  return 'report-section'
}

function renderBlocks(lines) {
  const blocks = []
  let index = 0
  while (index < lines.length) {
    const line = lines[index]
    if (!line.trim()) {
      index += 1
      continue
    }
    if (isTableRow(line)) {
      const table = []
      while (index < lines.length && (isTableRow(lines[index]) || isDivider(lines[index]))) {
        table.push(lines[index])
        index += 1
      }
      blocks.push(renderTable(table))
      continue
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = []
      while (index < lines.length && /^\s*[-*]\s+/.test(lines[index])) {
        items.push(`<li>${inline(lines[index].replace(/^\s*[-*]\s+/, ''))}</li>`)
        index += 1
      }
      blocks.push(`<ul>${items.join('')}</ul>`)
      continue
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = []
      while (index < lines.length && /^\s*\d+\.\s+/.test(lines[index])) {
        items.push(`<li>${inline(lines[index].replace(/^\s*\d+\.\s+/, ''))}</li>`)
        index += 1
      }
      blocks.push(`<ol>${items.join('')}</ol>`)
      continue
    }
    const paragraph = []
    while (
      index < lines.length
      && lines[index].trim()
      && !lines[index].startsWith('#')
      && !isTableRow(lines[index])
      && !/^\s*[-*]\s+/.test(lines[index])
      && !/^\s*\d+\.\s+/.test(lines[index])
    ) {
      paragraph.push(lines[index].trim())
      index += 1
    }
    if (paragraph.length) blocks.push(`<p>${inline(paragraph.join(' '))}</p>`)
  }
  return blocks.join('')
}

export function renderReportMarkdown(source) {
  const text = String(source || '').replace(/\r\n/g, '\n').trim()
  if (!text) return ''
  const lines = text.split('\n')
  const sections = []
  let title = ''
  let body = []
  function push() {
    const html = renderBlocks(body)
    if (!title && !html) return
    const klass = title ? sectionClass(title) : 'report-section'
    const heading = title ? `<h3>${inline(title)}</h3>` : ''
    sections.push(`<section class="${klass}">${heading}${html}</section>`)
  }
  for (const line of lines) {
    if (line.startsWith('### ') || line.startsWith('## ')) {
      push()
      title = line.replace(/^#{2,3}\s+/, '')
      body = []
      continue
    }
    body.push(line)
  }
  push()
  return sections.join('')
}
