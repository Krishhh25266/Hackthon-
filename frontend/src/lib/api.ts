// Typed client for the BusinessEdge AI backend (FastAPI, /api/v1).
// Every request carries the signed-in user's Supabase access token.
import { getAccessToken } from './supabase'

export const API_URL = (import.meta.env.VITE_API_URL ?? 'http://localhost:8000').replace(/\/+$/, '')
const PREFIX = '/api/v1'

export type RunStatus = 'queued' | 'running' | 'completed' | 'partially_completed' | 'failed' | 'cancelled'
export const TERMINAL: RunStatus[] = ['completed', 'partially_completed', 'failed', 'cancelled']

export interface Page<T> { items: T[]; total: number; limit: number; offset: number }

export interface Company {
  id: string; name: string; industry: string; description: string | null; website: string | null
  country: string | null; business_model: string | null; value_proposition: string | null
  memory_bank_id: string | null; my_role: string; created_at: string; updated_at: string
}

export interface ResearchRun {
  id: string; company_id: string; status: RunStatus; research_scope: Record<string, unknown>
  stats: { evidence_saved?: number; mock_data?: boolean; memory_prior?: { status?: string }; [k: string]: unknown }
  error_message: string | null; started_at: string | null; completed_at: string | null; created_at: string
}

export interface Evidence {
  id: string; competitor_id: string | null; research_run_id: string | null; category: string
  claim: string; claim_type: string; source_url: string | null; source_title: string | null
  publication_date: string | null; collected_at: string; confidence: string | number; verification_status: string
}

export interface Competitor {
  id: string; company_id: string; name: string; website: string | null; industry: string | null
  description: string | null; relationship_type: string; created_at: string
}

export const RELATIONSHIPS: { value: string; label: string }[] = [
  { value: 'direct', label: 'Direct competitor' },
  { value: 'indirect', label: 'Indirect competitor' },
  { value: 'substitute', label: 'Substitute' },
  { value: 'market_leader', label: 'Market leader' },
  { value: 'aspirational_benchmark', label: 'Aspirational benchmark' },
  { value: 'platform_ecosystem', label: 'Platform / ecosystem' },
]

export interface Memory {
  id: string | null; text: string; provenance: string; source_url: string | null; mentioned_at: string | null
}

export const CATEGORIES: { value: string; label: string }[] = [
  { value: 'products_services', label: 'Products & Services' },
  { value: 'pricing', label: 'Pricing' },
  { value: 'customer_reviews', label: 'Customer Reviews' },
  { value: 'news', label: 'News' },
  { value: 'marketing_positioning', label: 'Market Position' },
  { value: 'partnerships', label: 'Partnerships' },
  { value: 'financials', label: 'Financials' },
  { value: 'digital_experience', label: 'Digital Experience' },
]
export const categoryLabel = (v: string) =>
  CATEGORIES.find(c => c.value === v)?.label ?? v.replace(/_/g, ' ').replace(/^\w/, c => c.toUpperCase())

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) { super(message) }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = await getAccessToken()
  if (!token) throw new ApiError(401, 'Please log in first.')
  let res: Response
  try {
    res = await fetch(API_URL + PREFIX + path, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    })
  } catch {
    throw new ApiError(0, `Can't reach the backend at ${API_URL}. Is it running?`)
  }
  if (res.status === 204) return undefined as T
  const data = await res.json().catch(() => null)
  if (!res.ok) {
    const err = data?.error
    throw new ApiError(res.status, err?.message ?? `Request failed (${res.status}).`, err?.code)
  }
  return data as T
}

export const api = {
  listCompanies: () => request<Page<Company>>('GET', '/companies?limit=100'),
  getCompany: (id: string) => request<Company>('GET', `/companies/${id}`),
  createCompany: (body: { name: string; industry: string; website?: string }) =>
    request<Company>('POST', '/companies', body),
  listCompetitors: (companyId: string) =>
    request<Page<Competitor>>('GET', `/companies/${companyId}/competitors?limit=100`),
  addCompetitor: (companyId: string, body: { name: string; website?: string; relationship_type: string }) =>
    request<Competitor>('POST', `/companies/${companyId}/competitors`, body),
  deleteCompetitor: (competitorId: string) => request<void>('DELETE', `/competitors/${competitorId}`),
  startResearch: (companyId: string, categories?: string[]) =>
    request<ResearchRun>('POST', `/companies/${companyId}/research`, {
      include_own_company: true,
      ...(categories && categories.length ? { categories } : {}),
    }),
  getRun: (runId: string) => request<ResearchRun>('GET', `/research/${runId}`),
  listRuns: (companyId: string, limit = 100) =>
    request<Page<ResearchRun>>('GET', `/companies/${companyId}/research?limit=${limit}`),
  listEvidence: (companyId: string, limit = 100) =>
    request<Page<Evidence>>('GET', `/companies/${companyId}/evidence?limit=${limit}`),
  reflect: (companyId: string, query: string) =>
    request<{ answer: string; notice: string; based_on: Memory[] }>('POST', `/companies/${companyId}/memory/reflect`, { query, budget: 'mid' }),
  recall: (companyId: string, query: string) =>
    request<{ results: Memory[]; count: number }>('POST', `/companies/${companyId}/memory/recall`, { query }),
}

export function timeAgo(iso: string | null): string {
  if (!iso) return '—'
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}
