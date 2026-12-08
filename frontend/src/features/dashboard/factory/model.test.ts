import { describe, expect, it } from 'vitest'
import { confirmBlockedReason, coveredCount, shortHash, type ChecklistItem, type Intake } from '@/features/dashboard/factory/model'

const item = (key: string, status: ChecklistItem['status']): ChecklistItem => ({ key, label: key.toUpperCase(), status, answer: '', reason: '' })
const intake = (items: ChecklistItem[], extra: Partial<Intake> = {}): Intake => ({
  project_id: 'p', name: 'x', phase: 'in_progress', turns_used: 0, turns_max: 40, checklist: items, open: [], next_question: '',
  can_confirm: false, transcript: [], notice: '', ...extra,
})

describe('factory model', () => {
  it('shortens a hash to eight characters', () => {
    expect(shortHash('0123456789abcdef'.repeat(4))).toBe('01234567')
  })
  it('counts covered topics, not applicable ones included', () => {
    expect(coveredCount([item('a', 'answered'), item('b', 'not_applicable'), item('c', 'open')])).toBe(2)
  })
  it('names the open topics while the interview cannot finish', () => {
    expect(confirmBlockedReason(intake([item('users', 'open'), item('data', 'answered')]))).toContain('Still open: USERS.')
  })
  it('is empty when the interview can finish, and says it is finished afterwards', () => {
    expect(confirmBlockedReason(intake([item('a', 'answered')], { can_confirm: true, phase: 'ready_to_confirm' }))).toBe('')
    expect(confirmBlockedReason(intake([], { phase: 'confirmed' }))).toBe('The interview is finished.')
  })
})
