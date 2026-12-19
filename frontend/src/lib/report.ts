// Turns raw research evidence (page text from Tavily/Firecrawl) into a readable report:
// cleaned snippets, de-duplicated items, key facts and keyword-matched signals.
// Everything stays linked to its source; nothing here invents facts.
import type { Evidence } from './api'

export function cleanText(raw: string): string {
  return raw
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')            // images
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')          // links -> text
    .replace(/\\+/g, ' ')                             // stray escapes
    .replace(/\[\.\.\.\]/g, ' … ')
    .replace(/^#{1,6}\s*/gm, '')                      // headings
    .replace(/[*_`>|]{1,3}/g, ' ')                    // emphasis, quotes, tables
    .replace(/^\s*[-•]\s+/gm, '• ')
    .replace(/\s+/g, ' ')
    .trim()
}

export function snippet(raw: string, max = 320): string {
  const text = cleanText(raw)
  if (text.length <= max) return text
  const cut = text.slice(0, max)
  const end = Math.max(cut.lastIndexOf('. '), cut.lastIndexOf('! '), cut.lastIndexOf('? '))
  return (end > max * 0.5 ? cut.slice(0, end + 1) : cut.replace(/\s+\S*$/, '')) + (end > max * 0.5 ? '' : '…')
}

export function titleOf(e: Evidence): string {
  if (e.source_title) return cleanText(e.source_title)
  const heading = e.claim.match(/^#{1,3}\s*(.+)$/m)
  if (heading) return cleanText(heading[1])
  try { return e.source_url ? new URL(e.source_url).hostname.replace(/^www\./, '') : 'Source' } catch { return 'Source' }
}

const norm = (s: string) => cleanText(s).toLowerCase().replace(/[^a-z0-9]+/g, ' ').slice(0, 140)

/** One item per source page and per distinct text. */
export function dedupe(items: Evidence[]): Evidence[] {
  const seen = new Set<string>()
  return items.filter(e => {
    const keys = [e.source_url ? `u:${e.source_url}|${e.competitor_id ?? ''}` : '', `t:${norm(e.claim)}`].filter(Boolean)
    if (keys.some(k => seen.has(k))) return false
    keys.forEach(k => seen.add(k))
    return true
  })
}

export interface Fact { label: string; value: string; source?: string; sourceTitle?: string }

const FACT_PATTERNS: { label: string; res: RegExp[]; clean?: (v: string) => string }[] = [
  { label: 'Legal name', res: [/Legal name:\s*([^\n|]{2,80})/i] },
  { label: 'Headquarters', res: [/Headquarters?:\s*([^\n|]{3,80})/i, /headquartered in ([A-Z][A-Za-z .,'-]{2,60}?)(?:[.;(\n]| and | with )/] },
  { label: 'Founded', res: [/Founded:?\s*(?:in\s+)?((?:1[89]|20)\d{2})/i, /(?:was )?founded in ((?:1[89]|20)\d{2})/i, /(?:established|incorporated) in ((?:1[89]|20)\d{2})/i] },
  { label: 'Employees', res: [/Employees:?\s*(?:about|approx\.?|~|≈)?\s*([\d][\d,.]*\s*(?:k|K|\+|thousand)?)/, /((?:about|over|more than|approximately|nearly)?\s*[\d]{1,3}(?:,\d{3})+\+?)\s+(?:full[- ]time\s+)?employees/i, /employs\s+((?:about|over|more than|roughly|nearly|approximately)?\s*[\d]{1,3}(?:,\d{3})+\+?)\s+(?:people|staff|workers)/i] },
  { label: 'Industry', res: [/Industry:\s*([^\n|]{3,80})/i] },
  { label: 'Revenue', res: [/(?:annual )?revenue (?:of|was|reached|hit)\s*(?:about|over|nearly)?\s*(\$\s?[\d.,]+\s*(?:trillion|billion|million|bn|B|M))/i, /(\$\s?[\d.,]+\s*(?:trillion|billion|million))\s+in\s+(?:annual\s+)?revenue/i, /Annual revenue:\s*([\d.,]+\s*[BMT]\s*USD)/i] },
  { label: 'CEO', res: [/CEO:\s*([A-Z][A-Za-z.'-]+(?: [A-Z][A-Za-z.'-]+){1,3})/, /([A-Z][a-z]+ [A-Z][a-z'-]+),\s+(?:[A-Z][\w’']+\s+)?(?:CEO|chief executive)/, /(?:CEO|chief executive(?: officer)?)\s*,?\s+([A-Z][a-z]+(?: [A-Z][a-z.'-]+){1,2})/] },
]

/** Facts about the company itself, using the value most sources agree on. */
export function extractFacts(items: Evidence[]): Fact[] {
  const own = items.filter(e => !e.competitor_id)
  const facts: Fact[] = []
  for (const p of FACT_PATTERNS) {
    const votes = new Map<string, { n: number; e: Evidence; value: string }>()
    for (const e of own) {
      const text = e.claim.replace(/\\/g, ' ')
      for (const re of p.res) {
        const m = text.match(re)
        if (!m) continue
        const value = cleanText(m[1]).replace(/[,.;:\s]+$/, '').trim()
        if (value.length < 2) continue
        const key = value.toLowerCase()
        const v = votes.get(key) ?? { n: 0, e, value }
        v.n++
        votes.set(key, v)
        break
      }
    }
    const best = [...votes.values()].sort((a, b) => b.n - a.n)[0]
    if (best) facts.push({ label: p.label, value: best.value, source: best.e.source_url ?? undefined, sourceTitle: titleOf(best.e) })
  }
  return facts
}

export interface Signal { text: string; e: Evidence }

const OPPORTUNITY = /\b(launch(?:es|ed|ing)?|expan(?:d|ds|ded|sion)|growth|growing|grew|new market|partnership|partner(?:s|ed)? with|acquir(?:e|es|ed|ing)|record (?:high|revenue|quarter)|demand|opportunit(?:y|ies)|innovat\w+|award|praise[sd]?|unveil(?:s|ed)?|announc(?:es|ed))\b/i
const RISK = /\b(risk|lawsuit|sued|fine[sd]?|penalt(?:y|ies)|regulat\w+|antitrust|investigation|decline[sd]?|drop(?:ped|s)?|layoffs?|complain\w*|refund|shortage|delay(?:s|ed)?|breach|outage|competition|competitor|threat|slow(?:down|ing)|loss(?:es)?|criticis\w+|recall|dissatisfied|frustrat\w+)\b/i

function sentences(text: string): string[] {
  return text.split(/\n+|\s•\s|\[\.\.\.\]/)
    .filter(line => !/^\s*#/.test(line) && !/^\s*(PRESS RELEASE|Reviewed|Original review)/i.test(line))
    .flatMap(line => cleanText(line).replace(/^•\s*/, '').split(/(?<=[.!?])\s+(?=[A-Z0-9“"])/))
    .map(s => s.trim()).filter(s => s.length >= 50 && s.length <= 320)
}

/** Card body: the text without a leading heading that repeats the title. */
export function bodyOf(e: Evidence, max = 320): string {
  const lines = e.claim.split('\n')
  const title = titleOf(e).toLowerCase()
  while (lines.length > 1 && (/^\s*$/.test(lines[0]) || (cleanText(lines[0]).length < 120 && title.includes(cleanText(lines[0]).toLowerCase().slice(0, 40))) || /^\s*PRESS RELEASE/i.test(lines[0]))) lines.shift()
  return snippet(lines.join('\n'), max)
}

/** Sentences from sources that mention growth or risk words. Keyword matches, not conclusions. */
export function signals(items: Evidence[], limit = 8): { opportunities: Signal[]; risks: Signal[] } {
  const opportunities: Signal[] = [], risks: Signal[] = []
  const seen = new Set<string>()
  for (const e of items) {
    for (const s of sentences(e.claim)) {
      const k = norm(s)
      if (seen.has(k)) continue
      const isRisk = RISK.test(s), isOpp = OPPORTUNITY.test(s)
      if (isRisk && risks.length < limit) { risks.push({ text: s, e }); seen.add(k) }
      else if (isOpp && !isRisk && opportunities.length < limit) { opportunities.push({ text: s, e }); seen.add(k) }
    }
  }
  return { opportunities, risks }
}

export const PRODUCT_CATEGORIES = ['products_services', 'pricing', 'digital_experience', 'website', 'partnerships']
export const MARKET_CATEGORIES = ['marketing_positioning', 'news', 'customer_reviews', 'financials']
