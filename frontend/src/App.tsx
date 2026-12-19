import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { Area, AreaChart, ResponsiveContainer, Tooltip, XAxis } from 'recharts'
import { AlertTriangle, ArrowRight, Bell, BookOpen, Bot, BriefcaseBusiness, Building2, Check, ChevronRight, CircleHelp, Clock3, Download, ExternalLink, FileText, Layers3, LineChart, Loader2, LogOut, Menu, Plus, RefreshCw, Search, Settings, Share2, Sparkles, UsersRound, X, Zap } from 'lucide-react'
import HeroCore from './components/HeroCore'
import AuthModal from './components/AuthModal'
import { AuthProvider, displayName, initials, useAuth } from './lib/auth'
import { authConfigured } from './lib/supabase'
import { api, ApiError, API_URL, CATEGORIES, categoryLabel, TERMINAL, timeAgo, type Company, type Evidence, type Memory, type ResearchRun } from './lib/api'

type Page = 'landing'|'Dashboard'|'AI Research'|'Company Intelligence'|'Competitor Analysis'|'Market Research'|'Research History'|'Saved Reports'|'Settings'
type Go = (p: Page, companyId?: string) => void
const nav = [{name:'Dashboard',icon:Layers3},{name:'AI Research',icon:Sparkles},{name:'Company Intelligence',icon:Building2},{name:'Competitor Analysis',icon:UsersRound},{name:'Market Research',icon:LineChart},{name:'Research History',icon:Clock3},{name:'Saved Reports',icon:BookOpen}]
const errorText = (e: unknown) => e instanceof ApiError ? e.message : e instanceof Error ? e.message : 'Something went wrong.'

function Logo(){return <div className="brand"><span className="brand-mark">B</span><span>BusinessEdge AI</span></div>}
function PrimaryButton({children,onClick,disabled}:{children:ReactNode,onClick?:()=>void,disabled?:boolean}){return <button onClick={onClick} disabled={disabled} className="primary-btn">{children}<ArrowRight size={16}/></button>}
function ErrorNote({error,onRetry}:{error:string,onRetry?:()=>void}){return <div className="form-error"><AlertTriangle size={14}/><span>{error}</span>{onRetry&&<button onClick={onRetry}>Retry</button>}</div>}
function StatusBadge({status}:{status:ResearchRun['status']}){
  const done = status==='completed'||status==='partially_completed'
  const label = status.replace('_',' ')
  return <em className={'status '+(done?'ok':status==='failed'||status==='cancelled'?'bad':'busy')}>{done?<Check size={12}/>:status==='failed'?<X size={12}/>:<Loader2 size={12} className="spin"/>}{label.charAt(0).toUpperCase()+label.slice(1)}</em>
}

// ---- Workspace data: the user's companies and their research runs -----------
interface RunWithCompany extends ResearchRun { company: Company }
function useWorkspace(){
  const [companies,setCompanies]=useState<Company[]>([])
  const [runs,setRuns]=useState<RunWithCompany[]>([])
  const [loading,setLoading]=useState(true)
  const [error,setError]=useState('')
  const load=useCallback(async()=>{
    setLoading(true);setError('')
    try{
      const cs=(await api.listCompanies()).items
      const perCompany=await Promise.all(cs.map(async c=>(await api.listRuns(c.id)).items.map(r=>({...r,company:c}))))
      setCompanies(cs)
      setRuns(perCompany.flat().sort((a,b)=>b.created_at.localeCompare(a.created_at)))
    }catch(e){setError(errorText(e))}finally{setLoading(false)}
  },[])
  useEffect(()=>{load()},[load])
  return {companies,runs,loading,error,reload:load}
}

function Sidebar({page,go,mobileOpen,setMobileOpen}:{page:Page,go:Go,mobileOpen:boolean,setMobileOpen:(x:boolean)=>void}){return <aside className={'sidebar '+(mobileOpen?'open':'')}><div className="side-top"><Logo/><button aria-label="Close navigation" className="side-close" onClick={()=>setMobileOpen(false)}><X size={18}/></button></div><nav>{nav.map(({name,icon:Icon})=><button key={name} className={page===name?'nav-active':''} onClick={()=>{go(name as Page);setMobileOpen(false)}}><Icon size={15}/>{name}</button>)}</nav><div className="side-bottom"><button onClick={()=>go('Settings')}><Settings size={15}/>Settings</button><div className="plan"><span className="plan-icon"><Zap size={14}/></span><div><b>Hindsight memory</b><small>Connected per company</small></div></div></div></aside>}

function Topbar({toggleMenu,go}:{toggleMenu:()=>void,go:Go}){
  const {session,signOut}=useAuth()
  const [open,setOpen]=useState(false)
  const [q,setQ]=useState('')
  return <header className="topbar"><button className="mobile-menu" aria-label="Open menu" onClick={toggleMenu}><Menu size={20}/></button>
    <form className="global-search" onSubmit={e=>{e.preventDefault();go('AI Research')}}><Search size={16}/><input value={q} onChange={e=>setQ(e.target.value)} placeholder="Search companies, reports or insights..."/></form>
    <div className="header-actions"><button aria-label="Notifications"><Bell size={17}/></button><button aria-label="Help"><CircleHelp size={17}/></button>
      <div className="avatar-wrap"><button className="avatar" aria-label="Account" onClick={()=>setOpen(!open)}>{initials(session)}</button>
        {open&&<div className="account-menu"><small>{session?.user.email}</small><button onClick={async()=>{setOpen(false);await signOut()}}><LogOut size={14}/>Sign out</button></div>}
      </div></div></header>
}

function Metric({label,value,note,icon:Icon}:{label:string,value:string,note:string,icon:typeof Sparkles}){return <div className="metric"><div><span>{label}</span><b>{value}</b><small>{note}</small></div><div className="metric-icon"><Icon size={19}/></div></div>}

function greeting(){const h=new Date().getHours();return h<12?'Good Morning':h<18?'Good Afternoon':'Good Evening'}

function Dashboard({go}:{go:Go}){
  const {session}=useAuth()
  const {companies,runs,loading,error,reload}=useWorkspace()
  const evidence=runs.reduce((n,r)=>n+(r.stats.evidence_saved??0),0)
  const completed=runs.filter(r=>r.status==='completed'||r.status==='partially_completed').length
  const activity=useMemo(()=>{
    const days=[...Array(7)].map((_,i)=>{const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-6+i);return d})
    return days.map(d=>({d:d.toLocaleDateString(undefined,{weekday:'short'}),v:runs.filter(r=>{const t=new Date(r.created_at);return t>=d&&t.getTime()<d.getTime()+864e5}).length}))
  },[runs])
  const name=displayName(session)
  return <main className="page dashboard"><section className="welcome"><div><h1>{greeting()}{name?`, ${name}`:''} <span>👋</span></h1><p>Here’s your business intelligence overview for today.</p></div><button className="primary-btn" onClick={()=>go('AI Research')}><Plus size={16}/>New Research</button></section>
    {error&&<ErrorNote error={error} onRetry={reload}/>}
    <section className="metrics"><Metric label="Total Research" value={loading?'…':String(runs.length)} note="research runs" icon={LineChart}/><Metric label="Companies Analyzed" value={loading?'…':String(companies.length)} note="in your workspace" icon={Building2}/><Metric label="Evidence Collected" value={loading?'…':String(evidence)} note="claims with sources" icon={FileText}/><Metric label="Completed Runs" value={loading?'…':String(completed)} note={runs.length?`${Math.round(completed/runs.length*100)}% success`:'no runs yet'} icon={Zap}/></section>
    <section className="dash-grid"><div className="panel recent"><div className="panel-head"><h2>Recent Research</h2><button onClick={()=>go('Research History')}>View all <ArrowRight size={14}/></button></div>
      {!loading&&runs.length===0&&<p className="empty-line">No research yet. Start your first run.</p>}
      {runs.slice(0,3).map(r=><button className="company-row" key={r.id} onClick={()=>go('Company Intelligence',r.company_id)}><span className="company-mark">{r.company.name.charAt(0)}</span><div><b>{r.company.name}</b><small>Analyzed {timeAgo(r.completed_at??r.created_at)}</small></div><StatusBadge status={r.status}/></button>)}</div>
      <div className="panel chart"><div className="panel-head"><h2>Research Activity</h2><button aria-label="Refresh" onClick={reload}><RefreshCw size={15}/></button></div><div className="chart-box"><ResponsiveContainer width="100%" height="100%"><AreaChart data={activity}><defs><linearGradient id="fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="#245BFF" stopOpacity={.42}/><stop offset="100%" stopColor="#245BFF" stopOpacity={.02}/></linearGradient></defs><XAxis dataKey="d" axisLine={false} tickLine={false} tick={{fontSize:9,fill:'#a1abc0'}}/><Tooltip formatter={(v)=>[v,'Runs']}/><Area type="monotone" dataKey="v" stroke="#245BFF" strokeWidth={2.3} fill="url(#fill)"/></AreaChart></ResponsiveContainer></div></div></section>
    <section className="lower-insights"><div className="panel insight"><span className="icon-bubble"><Sparkles size={18}/></span><div><small>NEXT STEP</small><h3>{companies.length?`Refresh research on ${companies[0].name}`:'Research your first company'}</h3><p>New runs recall what Hindsight remembers from earlier research.</p></div><button aria-label="Start research" onClick={()=>go('AI Research')}><ArrowRight size={17}/></button></div><div className="panel insight"><span className="icon-bubble purple"><Bot size={18}/></span><div><small>LONG-TERM MEMORY</small><h3>Ask what you already know</h3><p>Search a company's Hindsight memory from its intelligence page.</p></div><button aria-label="Open company intelligence" onClick={()=>go('Company Intelligence',companies[0]?.id)}><ArrowRight size={17}/></button></div></section></main>
}

function parseTarget(input: string): { name: string; website?: string } {
  const t=input.trim()
  if(/^https?:\/\//i.test(t)||(/^[\w-]+(\.[\w-]+)+(\/.*)?$/.test(t)&&!t.includes(' '))){
    const url=/^https?:\/\//i.test(t)?t:`https://${t}`
    try{const host=new URL(url).hostname.replace(/^www\./,'');const base=host.split('.')[0];return {name:base.charAt(0).toUpperCase()+base.slice(1),website:url}}catch{/* fall through */}
  }
  return {name:t}
}

function Research({go}:{go:Go}){
  const [tab,setTab]=useState('Company Research')
  const [query,setQuery]=useState('')
  const [industry,setIndustry]=useState('')
  const [cats,setCats]=useState<string[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [run,setRun]=useState<ResearchRun|null>(null)
  const [company,setCompany]=useState<Company|null>(null)
  const [existing,setExisting]=useState<Company[]>([])
  useEffect(()=>{api.listCompanies().then(p=>setExisting(p.items)).catch(()=>{})},[])
  const target=parseTarget(query)
  const match=existing.find(c=>c.name.toLowerCase()===target.name.toLowerCase())

  // Poll the run until it finishes.
  useEffect(()=>{
    if(!run||TERMINAL.includes(run.status)) return
    const id=setTimeout(async()=>{try{setRun(await api.getRun(run.id))}catch(e){setError(errorText(e))}},2500)
    return ()=>clearTimeout(id)
  },[run])

  async function start(e?: FormEvent){
    e?.preventDefault()
    if(!target.name) return setError('Enter a company name or website.')
    if(!match&&!industry.trim()) return setError('Add the industry for a new company (e.g. Consumer Electronics).')
    setBusy(true);setError('');setRun(null)
    try{
      const c=match??await api.createCompany({name:target.name,industry:industry.trim(),...(target.website?{website:target.website}:{})})
      setCompany(c);if(!match)setExisting([...existing,c])
      setRun(await api.startResearch(c.id,cats))
    }catch(e){setError(errorText(e))}finally{setBusy(false)}
  }

  const finished=run&&TERMINAL.includes(run.status)
  return <main className="page research-page"><div className="section-title"><h1>AI Research Workspace</h1><p>Get deep, real-time insights on any company, market or industry.</p></div>
    <form className="research-card" onSubmit={start}><div className="tabs">{['Company Research','Market Research','Custom Query'].map(t=><button type="button" key={t} className={tab===t?'selected':''} onClick={()=>setTab(t)}>{t}</button>)}</div>
      {tab!=='Company Research'?<div className="notice">{tab} isn't available in the backend yet. Use Company Research.</div>:<>
      <div className="research-input"><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="Enter company name or website (e.g., Apple, https://apple.com)"/><Search size={20}/></div>
      {query.trim()&&(match?<p className="hint">Using <b>{match.name}</b> from your workspace.</p>:<div className="research-input small"><input value={industry} onChange={e=>setIndustry(e.target.value)} placeholder="Industry (required for a new company), e.g. Consumer Electronics"/></div>)}
      <div className="chips">{CATEGORIES.map(c=><button type="button" key={c.value} className={cats.includes(c.value)?'on':''} onClick={()=>setCats(cats.includes(c.value)?cats.filter(x=>x!==c.value):[...cats,c.value])}>{c.label}</button>)}</div>
      <p className="hint">{cats.length?`${cats.length} focus area${cats.length>1?'s':''} selected.`:'No focus selected: the backend picks categories for this industry.'}</p></>}
    </form>
    {error&&<ErrorNote error={error}/>}
    <PrimaryButton onClick={()=>start()} disabled={busy||tab!=='Company Research'||(!!run&&!finished)}>{busy?'Starting…':'Start Research'}</PrimaryButton>
    <AnimatePresence>{run&&company&&<motion.div initial={{opacity:0,y:16}} animate={{opacity:1,y:0}} exit={{opacity:0}} className="progress-card"><div className="progress-top"><div><span className="spinner">{finished?<Check size={18}/>:<Loader2 size={18} className="spin"/>}</span><div><h3>{finished?'Research finished':'Researching'} {company.name}</h3><p>{finished?`${run.stats.evidence_saved??0} evidence items saved with sources.`:'Searching the web with Tavily and extracting pages with Firecrawl…'}</p></div></div><StatusBadge status={run.status}/></div>
      {run.stats.mock_data&&<div className="notice">The backend is using mock research providers, so these results are sample data.</div>}
      {run.stats.memory_prior?.status==='used'&&<div className="notice info">Hindsight recalled earlier research on this company and used it in this run.</div>}
      {run.error_message&&<ErrorNote error={run.error_message}/>}
      {finished&&<button className="primary-btn" onClick={()=>go('Company Intelligence',company.id)}>View intelligence <ArrowRight size={16}/></button>}</motion.div>}</AnimatePresence></main>
}

function CompanyPicker({go}:{go:Go}){
  const {companies,loading,error,reload}=useWorkspace()
  return <main className="page intel-page"><div className="section-title"><h1>Company Intelligence</h1><p>Pick a company to see its research, sources and memory.</p></div>
    {error&&<ErrorNote error={error} onRetry={reload}/>}
    {loading?<p className="empty-line">Loading…</p>:companies.length===0?<div className="placeholder"><span className="empty-icon"><Building2 size={28}/></span><h1>No companies yet</h1><p>Start a research run to add one.</p><PrimaryButton onClick={()=>go('AI Research')}>Start Research</PrimaryButton></div>:
    <div className="panel">{companies.map(c=><button className="company-row" key={c.id} onClick={()=>go('Company Intelligence',c.id)}><span className="company-mark">{c.name.charAt(0)}</span><div><b>{c.name}</b><small>{c.industry} · updated {timeAgo(c.updated_at)}</small></div><ChevronRight size={16} className="row-arrow"/></button>)}</div>}</main>
}

function Intelligence({companyId,go}:{companyId:string,go:Go}){
  const [company,setCompany]=useState<Company|null>(null)
  const [evidence,setEvidence]=useState<Evidence[]>([])
  const [runs,setRuns]=useState<ResearchRun[]>([])
  const [error,setError]=useState('')
  const [tab,setTab]=useState('Overview')
  const load=useCallback(async()=>{setError('');try{const [c,e,r]=await Promise.all([api.getCompany(companyId),api.listEvidence(companyId),api.listRuns(companyId,20)]);setCompany(c);setEvidence(e.items);setRuns(r.items)}catch(e){setError(errorText(e))}},[companyId])
  useEffect(()=>{load()},[load])
  const sources=useMemo(()=>{const m=new Map<string,{url:string,title:string,count:number}>();evidence.forEach(e=>{if(!e.source_url)return;const s=m.get(e.source_url)??{url:e.source_url,title:e.source_title??e.source_url,count:0};s.count++;m.set(e.source_url,s)});return [...m.values()].sort((a,b)=>b.count-a.count)},[evidence])
  const byCategory=useMemo(()=>{const m=new Map<string,number>();evidence.forEach(e=>m.set(e.category,(m.get(e.category)??0)+1));return [...m.entries()].sort((a,b)=>b[1]-a[1])},[evidence])
  function exportJson(){if(!company)return;const blob=new Blob([JSON.stringify({company,runs,evidence},null,2)],{type:'application/json'});const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=`${company.name.replace(/\W+/g,'-').toLowerCase()}-intelligence.json`;a.click();URL.revokeObjectURL(a.href)}
  if(error) return <main className="page intel-page"><ErrorNote error={error} onRetry={load}/></main>
  if(!company) return <main className="page intel-page"><p className="empty-line">Loading…</p></main>
  const last=runs[0]
  return <main className="page intel-page"><div className="crumb"><button onClick={()=>go('Company Intelligence','')}>Company Intelligence</button> <ChevronRight size={13}/> {company.name}</div>
    <section className="company-hero"><div className="apple-mark">{company.name.charAt(0)}</div><div><h1>{company.name}</h1>{company.website?<a href={company.website} target="_blank" rel="noreferrer">{company.website}</a>:<a>{company.industry}</a>}</div><div className="company-actions"><button onClick={()=>go('AI Research')}><RefreshCw size={15}/>New Run</button><button onClick={exportJson}><Download size={15}/>Export</button><button className="share" onClick={()=>navigator.clipboard?.writeText(window.location.href)}><Share2 size={15}/>Share</button></div></section>
    <div className="tabs report-tabs">{['Overview','Evidence','Sources','Memory'].map(t=><button key={t} className={tab===t?'selected':''} onClick={()=>setTab(t)}>{t}{t==='Evidence'?` (${evidence.length})`:t==='Sources'?` (${sources.length})`:''}</button>)}</div>
    {tab==='Overview'&&<section className="overview"><div><h2>Company Overview</h2><p>{company.description??company.value_proposition??`${company.name} operates in ${company.industry}. ${evidence.length?`${evidence.length} evidence items have been collected so far.`:'Run research to collect evidence.'}`}</p>
      <div className="detail-grid">{[['Industry',company.industry],['Country',company.country??'—'],['Research runs',String(runs.length)],['Last run',last?`${last.status.replace('_',' ')} · ${timeAgo(last.created_at)}`:'—']].map(([l,v])=><div key={l}><small>{l}</small><b>{v}</b></div>)}</div>
      {byCategory.length>0&&<><h2 className="sub">Evidence by area</h2><div className="cat-bars">{byCategory.map(([c,n])=><div key={c}><span>{categoryLabel(c)}</span><i style={{width:`${n/byCategory[0][1]*100}%`}}/><b>{n}</b></div>)}</div></>}</div><div className="orbital-apple"><span>{company.name.charAt(0)}</span></div></section>}
    {tab==='Evidence'&&<section className="list-panel">{evidence.length===0?<p className="empty-line">No evidence yet.</p>:evidence.map(e=><article key={e.id} className="evidence"><div className="evidence-meta"><span className="tag">{categoryLabel(e.category)}</span><span className="tag muted">{e.claim_type}</span><span className="tag muted">{e.verification_status}</span><span className="conf">confidence {Math.round(Number(e.confidence)*100)}%</span></div><p>{e.claim}</p>{e.source_url&&<a href={e.source_url} target="_blank" rel="noreferrer">{e.source_title??e.source_url} <ExternalLink size={11}/></a>}</article>)}</section>}
    {tab==='Sources'&&<section className="list-panel">{sources.length===0?<p className="empty-line">No sources yet.</p>:sources.map(s=><a key={s.url} className="source-row" href={s.url} target="_blank" rel="noreferrer"><div><b>{s.title}</b><small>{s.url}</small></div><span className="tag muted">{s.count} claim{s.count>1?'s':''}</span><ExternalLink size={13}/></a>)}</section>}
    {tab==='Memory'&&<MemoryTab company={company}/>}
    <p className="disclaimer">Research evidence is a source's claim, not verified fact. Check the linked sources.</p></main>
}

const PROVENANCE: Record<string,string> = { user_provided:'You provided', unverified_research:'Unverified research', system_record:'System record', ai_interpretation:'AI interpretation', memory_synthesis:'Hindsight synthesis' }
function MemoryTab({company}:{company:Company}){
  const [q,setQ]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [results,setResults]=useState<Memory[]|null>(null)
  const [shown,setShown]=useState(10)
  async function ask(e:FormEvent){e.preventDefault();if(q.trim().length<2)return;setBusy(true);setError('');try{setResults((await api.recall(company.id,q.trim())).results);setShown(10)}catch(err){setError(errorText(err))}finally{setBusy(false)}}
  return <section className="list-panel"><form className="research-input memory-search" onSubmit={ask}><input value={q} onChange={e=>setQ(e.target.value)} placeholder={`Ask Hindsight what it remembers about ${company.name}, e.g. "pricing changes"`}/><button type="submit" aria-label="Search memory" disabled={busy}>{busy?<Loader2 size={18} className="spin"/>:<Search size={18}/>}</button></form>
    {!company.memory_bank_id&&<div className="notice">This company has no memory bank yet. One is created when Hindsight is configured on the backend.</div>}
    {error&&<ErrorNote error={error}/>}
    {results&&results.length===0&&<p className="empty-line">Nothing in memory matches that yet.</p>}
    {results&&results.length>0&&<p className="hint">{results.length} memories found{results.length>shown?`, showing ${shown}`:''}.</p>}
    {results?.slice(0,shown).map((m,i)=><article key={m.id??i} className="evidence"><div className="evidence-meta"><span className={'tag '+(m.provenance==='unverified_research'?'warn':'')}>{PROVENANCE[m.provenance]??m.provenance}</span>{m.mentioned_at&&<span className="conf">{timeAgo(m.mentioned_at)}</span>}</div><p>{m.text}</p>{m.source_url&&<a href={m.source_url} target="_blank" rel="noreferrer">{m.source_url} <ExternalLink size={11}/></a>}</article>)}
    {results&&results.length>shown&&<button className="secondary-btn more" onClick={()=>setShown(shown+10)}>Show more</button>}</section>
}

function History({go}:{go:Go}){
  const {runs,loading,error,reload}=useWorkspace()
  return <main className="page intel-page"><div className="section-title"><h1>Research History</h1><p>Every research run across your companies.</p></div>
    {error&&<ErrorNote error={error} onRetry={reload}/>}
    <div className="panel">{loading?<p className="empty-line">Loading…</p>:runs.length===0?<p className="empty-line">No research yet.</p>:runs.map(r=><button className="company-row" key={r.id} onClick={()=>go('Company Intelligence',r.company_id)}><span className="company-mark">{r.company.name.charAt(0)}</span><div><b>{r.company.name}</b><small>{new Date(r.created_at).toLocaleString()} · {r.stats.evidence_saved??0} evidence</small></div><StatusBadge status={r.status}/></button>)}</div></main>
}

function SettingsPage(){
  const {session}=useAuth()
  return <main className="page intel-page"><div className="section-title"><h1>Settings</h1><p>Workspace connection details.</p></div>
    <div className="panel settings"><div><small>Signed in as</small><b>{session?.user.email}</b></div><div><small>Backend API</small><b>{API_URL}</b></div><div><small>Research</small><b>Tavily search · Firecrawl extraction</b></div><div><small>Long-term memory</small><b>Hindsight Cloud (one bank per company)</b></div></div></main>
}

function Placeholder({page}:{page:Page}){const text:Record<string,string>={'Competitor Analysis':'Compare positioning, company signals and market strength.','Market Research':'Map trends, market dynamics and emerging opportunities.','Saved Reports':'Manage exported intelligence and strategic briefs.'};return <main className="page placeholder"><span className="empty-icon"><BriefcaseBusiness size={28}/></span><h1>{page}</h1><p>{text[page] ?? ''}</p><p className="hint">Coming soon.</p></main>}

function Landing({go,onLogin}:{go:Go,onLogin:()=>void}){return <div className="landing"><header className="landing-nav"><Logo/><nav><a>Product</a><a>Solutions</a><a>Pricing</a><a>Resources</a></nav><div><button className="login" onClick={onLogin}>Log in</button><button className="primary-btn" onClick={()=>go('Dashboard')}>Get Started</button></div></header><section className="hero"><div className="hero-copy"><span className="eyebrow">AI-Powered Business Intelligence</span><h1>Turn Company Data<br/>into Business Decisions</h1><p>Research, analyze and understand any company with real-time web data, advanced AI and long-term intelligence.</p><div className="hero-actions"><PrimaryButton onClick={()=>go('AI Research')}>Start Research</PrimaryButton><button className="secondary-btn"><span className="play">▶</span>Watch Demo</button></div><div className="feature-line"><div><Zap size={21}/><b>Real-time Research</b><small>with Tavily</small></div><div><Layers3 size={21}/><b>Deep Web Extraction</b><small>with Firecrawl</small></div><div><span className="infinity">∞</span><b>Long-term Memory</b><small>with Hindsight</small></div></div></div><HeroCore/></section><section className="capabilities"><div><span>01</span><h2>Research with exceptional context.</h2></div><p>BusinessEdge AI brings company signals, market perspective and research history together in one focused workspace.</p><div className="cap-grid"><article><Search/><h3>Research any company</h3><p>Start with a name, website, market or strategic question.</p></article><article><Bot/><h3>Understand the signal</h3><p>Move from raw findings to a decision-ready picture.</p></article><article><LineChart/><h3>Track the market</h3><p>See competitors, positioning and emerging opportunities.</p></article></div></section><section className="landing-cta"><div><span className="eyebrow">Designed for decisive teams</span><h2>Build your intelligence advantage.</h2><p>Make every strategic conversation better informed.</p><PrimaryButton onClick={()=>go('Dashboard')}>Open workspace</PrimaryButton></div></section><footer><Logo/><span>© 2026 BusinessEdge AI</span><div><a>Privacy</a><a>Terms</a><a>Contact</a></div></footer></div>}

function Shell(){
  const {session,loading}=useAuth()
  const [page,setPage]=useState<Page>('landing')
  const [companyId,setCompanyId]=useState('')
  const [mobileOpen,setMobileOpen]=useState(false)
  const [authFor,setAuthFor]=useState<Page|null>(null)
  const go:Go=(p,id)=>{
    if(p!=='landing'&&!session){setAuthFor(p);return}
    if(id!==undefined)setCompanyId(id)
    setPage(p);window.scrollTo(0,0)
  }
  // Signed out (or session expired) while inside the workspace: back to the landing page.
  useEffect(()=>{if(!loading&&!session&&page!=='landing')setPage('landing')},[session,loading,page])
  const modal=authFor&&<AuthModal onClose={()=>setAuthFor(null)} onSignedIn={()=>{setPage(authFor);setAuthFor(null)}}/>
  if(page==='landing') return <><Landing go={go} onLogin={()=>setAuthFor('Dashboard')}/>{modal}</>
  return <div className="app-shell"><Sidebar page={page} go={go} mobileOpen={mobileOpen} setMobileOpen={setMobileOpen}/><div className="workspace"><Topbar toggleMenu={()=>setMobileOpen(true)} go={go}/>
    {page==='Dashboard'?<Dashboard go={go}/>:page==='AI Research'?<Research go={go}/>:page==='Company Intelligence'?(companyId?<Intelligence key={companyId} companyId={companyId} go={go}/>:<CompanyPicker go={go}/>):page==='Research History'?<History go={go}/>:page==='Settings'?<SettingsPage/>:<Placeholder page={page}/>}
  </div>{!authConfigured&&<div className="config-banner">Sign-in isn't configured: set VITE_SUPABASE_URL and VITE_SUPABASE_PUBLISHABLE_KEY in frontend/.env.</div>}</div>
}

export default function App(){return <AuthProvider><Shell/></AuthProvider>}
