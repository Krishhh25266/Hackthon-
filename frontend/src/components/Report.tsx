import { useEffect, useMemo, useState } from 'react'
import { ExternalLink, Loader2, Plus, RefreshCw, Sparkles, TrendingDown, TrendingUp } from 'lucide-react'
import { api, ApiError, categoryLabel, type Company, type Competitor, type Evidence } from '../lib/api'
import { bodyOf, dedupe, extractFacts, MARKET_CATEGORIES, PRODUCT_CATEGORIES, signals, titleOf, type Signal } from '../lib/report'

const host = (url: string | null) => { try { return url ? new URL(url).hostname.replace(/^www\./, '') : '' } catch { return '' } }

/** A cleaned, readable evidence card. */
export function EvidenceCard({ e, subject, max = 320 }: { e: Evidence; subject?: string; max?: number }) {
  return <article className="evidence report-card">
    <div className="evidence-meta">{subject && <span className="tag subject">{subject}</span>}<span className="tag">{categoryLabel(e.category)}</span>{e.publication_date && <span className="conf">{new Date(e.publication_date).toLocaleDateString()}</span>}</div>
    <h3>{titleOf(e)}</h3>
    <p>{bodyOf(e, max)}</p>
    {e.source_url && <a href={e.source_url} target="_blank" rel="noreferrer">{host(e.source_url)} <ExternalLink size={11} /></a>}
  </article>
}

/** An answer written by Hindsight from this company's stored memories. Cached in the browser. */
function HindsightAnswer({ company, id, title, query, cta }: { company: Company; id: string; title: string; query: string; cta: string }) {
  const key = `be:reflect:${company.id}:${id}`
  const [answer, setAnswer] = useState<string>(() => localStorage.getItem(key) ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function ask() {
    setBusy(true); setError('')
    try { const r = await api.reflect(company.id, query); setAnswer(r.answer); localStorage.setItem(key, r.answer) }
    catch (e) { setError(e instanceof ApiError ? e.message : 'Hindsight could not answer right now.') }
    finally { setBusy(false) }
  }
  return <div className="ai-card">
    <div className="ai-head"><span className="tag purple"><Sparkles size={11} /> Hindsight synthesis</span><b>{title}</b>
      <button className="secondary-btn small" onClick={ask} disabled={busy}>{busy ? <Loader2 size={13} className="spin" /> : answer ? <RefreshCw size={13} /> : <Sparkles size={13} />}{busy ? 'Thinking…' : answer ? 'Refresh' : cta}</button></div>
    {error && <div className="form-error">{error}</div>}
    {answer ? <div className="ai-answer">{answer.split(/\n+/).map((l, i) => <p key={i}>{l.replace(/^\s*[-*•]\s*/, '• ').replace(/\*\*/g, '')}</p>)}</div>
      : !busy && <p className="hint">Hindsight reads everything stored for {company.name} and writes an answer. It's an interpretation: check the sources below.</p>}
  </div>
}

function SignalList({ items, icon, empty, subjectOf }: { items: Signal[]; icon: 'up' | 'down'; empty: string; subjectOf: (e: Evidence) => string }) {
  if (!items.length) return <p className="empty-line">{empty}</p>
  return <ul className="signals">{items.map((s, i) => <li key={i}>{icon === 'up' ? <TrendingUp size={14} className="up" /> : <TrendingDown size={14} className="down" />}<div><p>{s.text}</p><small><span className="tag subject">{subjectOf(s.e)}</span> {s.e.source_url ? <a href={s.e.source_url} target="_blank" rel="noreferrer">{host(s.e.source_url)} <ExternalLink size={10} /></a> : titleOf(s.e)}</small></div></li>)}</ul>
}

export function useReport(evidence: Evidence[]) {
  return useMemo(() => {
    const unique = dedupe(evidence)
    const own = unique.filter(e => !e.competitor_id)
    return {
      unique,
      facts: extractFacts(evidence),
      products: own.filter(e => PRODUCT_CATEGORIES.includes(e.category)),
      market: own.filter(e => MARKET_CATEGORIES.includes(e.category)),
      sig: signals(unique),
    }
  }, [evidence])
}

export function OverviewTab({ company, evidence, runsCount, lastRun }: { company: Company; evidence: Evidence[]; runsCount: number; lastRun: string }) {
  const { facts, unique } = useReport(evidence)
  const fact = (l: string) => facts.find(f => f.label === l)
  const rows: [string, string, string | undefined][] = [
    ['Industry', fact('Industry')?.value ?? company.industry, fact('Industry')?.source],
    ['Headquarters', fact('Headquarters')?.value ?? company.country ?? '—', fact('Headquarters')?.source],
    ['Founded', fact('Founded')?.value ?? '—', fact('Founded')?.source],
    ['Employees', fact('Employees')?.value ?? '—', fact('Employees')?.source],
  ]
  const extra = facts.filter(f => ['Legal name', 'CEO', 'Revenue'].includes(f.label))
  return <>
    <section className="overview"><div><h2>Company Overview</h2>
      <p>{company.description ?? company.value_proposition ?? `${company.name} · ${company.industry}. ${unique.length ? `${unique.length} distinct sources collected across ${runsCount} research run${runsCount === 1 ? '' : 's'} (last: ${lastRun}).` : 'Run research to collect evidence.'}`}</p>
      <div className="detail-grid">{rows.map(([l, v, src]) => <div key={l}><small>{l}</small><b title={src ? `From ${src}` : undefined}>{v}</b></div>)}</div>
      {extra.length > 0 && <div className="detail-grid extra">{extra.map(f => <div key={f.label}><small>{f.label}</small><b title={f.source ? `From ${f.source}` : undefined}>{f.value}</b></div>)}</div>}
      {facts.length > 0 && <p className="hint">Facts are pulled from the collected sources (hover to see which). Missing ones weren't found in any source yet.</p>}
    </div><div className="orbital-apple"><span>{company.name.charAt(0)}</span></div></section>
    <HindsightAnswer company={company} id="summary" title={`What ${company.name} does`} cta="Summarize with Hindsight"
      query={`Using only the stored research, write a short company profile of ${company.name}: what it does and sells, who its customers are, where it is headquartered, when it was founded and how big it is. Say "not found" for anything the research does not cover. Keep it under 120 words.`} />
  </>
}

export function ProductsTab({ company, evidence }: { company: Company; evidence: Evidence[] }) {
  const { products, market } = useReport(evidence)
  return <section className="list-panel">
    <h2 className="section-h">Products, services & pricing</h2>
    {products.length === 0 ? <p className="empty-line">No product or pricing sources yet. Start a run with the “Products & Services” and “Pricing” focus areas selected.</p> : <div className="card-grid">{products.map(e => <EvidenceCard key={e.id} e={e} />)}</div>}
    <h2 className="section-h">Market position, news & reviews</h2>
    {market.length === 0 ? <p className="empty-line">No market or news sources yet for {company.name}.</p> : <div className="card-grid">{market.slice(0, 12).map(e => <EvidenceCard key={e.id} e={e} max={260} />)}</div>}
  </section>
}

export function CompetitorsTab({ company, evidence, rivals, onManage }: { company: Company; evidence: Evidence[]; rivals: Competitor[]; onManage: () => void }) {
  const { unique } = useReport(evidence)
  const [open, setOpen] = useState<string>('')
  useEffect(() => { if (!open && rivals[0]) setOpen(rivals[0].id) }, [rivals, open])
  if (rivals.length === 0) return <section className="list-panel"><div className="panel empty-cta"><p>No competitors added for {company.name} yet. Add them, then run research to compare.</p><button className="primary-btn" onClick={onManage}><Plus size={15} />Add competitors</button></div></section>
  return <section className="list-panel">
    <div className="comp-cards">{rivals.map(r => { const n = unique.filter(e => e.competitor_id === r.id).length; return <button key={r.id} className={'comp-card' + (open === r.id ? ' on' : '')} onClick={() => setOpen(r.id)}><span className="company-mark">{r.name.charAt(0)}</span><div><b>{r.name}</b><small>{r.relationship_type.replace(/_/g, ' ')} · {n} source{n === 1 ? '' : 's'}</small></div></button> })}
      <button className="comp-card add" onClick={onManage}><Plus size={16} /><b>Manage</b></button></div>
    {rivals.filter(r => r.id === open).map(r => { const items = unique.filter(e => e.competitor_id === r.id); return <div key={r.id}>
      <HindsightAnswer company={company} id={`vs-${r.id}`} title={`${company.name} vs ${r.name}`} cta="Compare with Hindsight"
        query={`Using only the stored research, compare ${company.name} with its competitor ${r.name}: products, pricing, positioning and customer sentiment. Point out where ${r.name} is stronger and where ${company.name} is stronger. Say what the research does not cover.`} />
      {items.length === 0 ? <p className="empty-line">No research on {r.name} yet. Run research from Competitor Analysis to include it.</p> : <div className="card-grid">{items.slice(0, 12).map(e => <EvidenceCard key={e.id} e={e} subject={r.name} max={260} />)}</div>}
    </div> })}
  </section>
}

export function OppsRisksTab({ company, evidence, rivals }: { company: Company; evidence: Evidence[]; rivals: Competitor[] }) {
  const { sig } = useReport(evidence)
  const subjectOf = (e: Evidence) => e.competitor_id ? (rivals.find(r => r.id === e.competitor_id)?.name ?? 'Competitor') : company.name
  return <section className="list-panel">
    <div className="two-col">
      <div><HindsightAnswer company={company} id="opps" title="Opportunities" cta="Find opportunities"
        query={`Using only the stored research about ${company.name} and its competitors, list the 3 to 5 most important growth opportunities for ${company.name}. One line each, with the evidence it is based on.`} />
        <h3 className="col-h"><TrendingUp size={15} className="up" /> Growth signals in sources</h3>
        <SignalList items={sig.opportunities} icon="up" empty="No growth signals found in the sources yet." subjectOf={subjectOf} /></div>
      <div><HindsightAnswer company={company} id="risks" title="Risks" cta="Find risks"
        query={`Using only the stored research about ${company.name} and its competitors, list the 3 to 5 most important risks or weaknesses for ${company.name} (for example customer complaints, competition, regulation). One line each, with the evidence it is based on.`} />
        <h3 className="col-h"><TrendingDown size={15} className="down" /> Risk signals in sources</h3>
        <SignalList items={sig.risks} icon="down" empty="No risk signals found in the sources yet." subjectOf={subjectOf} /></div>
    </div>
    <p className="hint">Signals are sentences from the sources that mention growth or risk words. They're quotes, not conclusions.</p>
  </section>
}
