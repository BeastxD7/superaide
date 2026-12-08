// What the factory pages read from /app/factory (backend software_factory/prd_routes.py and intake/routes.py).
// Which button is enabled, and why not, is decided by the server; the page only shows it.

export type Stage = 'intake' | 'prd' | 'approved' | 'stale' | 'rejected'
export type ProjectRow = { project_id: string; name: string; stage: Stage; created_at: string }
export type ProjectPage = { items: ProjectRow[]; next_cursor: string | null; has_more: boolean }

export type ChecklistItem = { key: string; label: string; status: 'open' | 'answered' | 'not_applicable'; answer: string; reason: string }
export type Intake = {
  project_id: string
  name: string
  phase: 'in_progress' | 'ready_to_confirm' | 'confirmed' | 'capped'
  turns_used: number
  turns_max: number
  checklist: ChecklistItem[]
  open: string[]
  next_question: string
  can_confirm: boolean
  transcript: { who: 'client' | 'analyst'; text: string }[]
  notice: string
  paused?: boolean
  message?: string
}

export type Scenario = { title: string; given: string[]; when: string[]; then: string[] }
export type Requirement = { id: string; title: string; description: string; status: 'active' | 'retired'; retired_reason: string; scenarios: Scenario[] }
export type Question = { id: string; text: string; status: 'open' | 'resolved'; answer: string }
export type Baseline = {
  kind: string
  state: 'not_ready' | 'awaiting' | 'approved' | 'rejected' | 'stale'
  version: number | null
  content_hash: string
  approved_by_person_id: string | null
  decided_at: string | null
}
export type Prd = {
  project_id: string
  name: string
  intake_confirmed: boolean
  has_prd: boolean
  finalized: boolean
  requirements: Requirement[]
  assumptions: { id: string; text: string }[]
  decisions: { id: string; title: string; decision: string; reason: string }[]
  questions: Question[]
  open_questions: number
  problems: { markers: string[]; requirements_without_scenarios: string[]; empty: boolean; ready: boolean }
  client_view: string
  baseline: Baseline
  draft_blocked_reason: string
  finalize_blocked_reason: string
  approve_blocked_reason: string
  paused?: boolean
  message?: string
}

export const STAGE_LABEL: Record<Stage, string> = {
  intake: 'Interview',
  prd: 'PRD in progress',
  approved: 'PRD approved',
  stale: 'Changed since approval',
  rejected: 'PRD rejected',
}

/** The first eight characters of a SHA-256 hash: enough to compare by eye. */
export const shortHash = (hash: string) => hash.slice(0, 8)

export const coveredCount = (items: ChecklistItem[]) => items.filter((i) => i.status !== 'open').length

/** Why the interview cannot be finished yet, in the owner's words; '' when it can. */
export function confirmBlockedReason(i: Intake): string {
  if (i.phase === 'confirmed') return 'The interview is finished.'
  if (i.can_confirm) return ''
  const names = i.checklist.filter((c) => c.status === 'open').map((c) => c.label)
  return `Still open: ${names.join(', ')}. Every topic needs an answer, or a reason it does not apply.`
}
