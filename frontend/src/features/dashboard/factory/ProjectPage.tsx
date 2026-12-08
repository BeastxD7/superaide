'use client'

import { ArrowLeft, Check, Circle, MinusCircle } from 'lucide-react'
import Link from 'next/link'
import { useParams } from 'next/navigation'
import { useCallback, useEffect, useState } from 'react'
import { PageContainer, PageHeader } from '@/components/layout'
import { LoadError, Loading } from '@/components/load-state'
import { Notice } from '@/components/site'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import {
  confirmBlockedReason,
  coveredCount,
  shortHash,
  type Intake,
  type Prd,
  type Question,
  type Requirement,
} from '@/features/dashboard/factory/model'
import { errorMessage, useAction } from '@/lib/action'
import { call } from '@/lib/api'
import { formatWhen } from '@/lib/dates'
import { useSession } from '@/lib/session-context'

export function ProjectPage() {
  const { id } = useParams<{ id: string }>()
  const base = `/factory/projects/${id}`
  const [intake, setIntake] = useState<Intake | null>(null)
  const [prd, setPrd] = useState<Prd | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [i, p] = await Promise.all([call<Intake>(`${base}/intake`), call<Prd>(`${base}/prd`)])
      setIntake(i)
      setPrd(p)
      setError(null)
    } catch (e) {
      setError(errorMessage(e))
    }
  }, [base])
  useEffect(() => {
    void load()
  }, [load])

  return (
    <PageContainer width="reading">
      <Link href="/dashboard/factory" className="inline-flex items-center gap-1.5 text-sm text-muted hover:text-ink">
        <ArrowLeft className="size-4" aria-hidden /> Software factory
      </Link>
      {error && !intake ? (
        <div className="mt-6">
          <LoadError what="this project" error={error} onRetry={load} />
        </div>
      ) : !intake || !prd ? (
        <div className="mt-6">
          <Loading />
        </div>
      ) : (
        <>
          <PageHeader className="mt-3" title={intake.name} description="Discovery and requirements. Nothing is built from this yet; building comes in a later phase." />
          <Interview base={base} intake={intake} setIntake={setIntake} onConfirmed={load} />
          <Requirements base={base} intake={intake} prd={prd} setPrd={setPrd} />
          <SignOff base={base} prd={prd} setPrd={setPrd} />
        </>
      )}
    </PageContainer>
  )
}

// --- the interview -------------------------------------------------------------------------------------------

function Interview({ base, intake, setIntake, onConfirmed }: { base: string; intake: Intake; setIntake: (i: Intake) => void; onConfirmed: () => unknown }) {
  const [text, setText] = useState('')
  const send = useAction()
  const confirm = useAction()
  const done = intake.phase === 'confirmed'
  const covered = coveredCount(intake.checklist)
  const reason = confirmBlockedReason(intake)

  function submit() {
    const said = text.trim()
    if (!said) return
    void send.run(async () => {
      setIntake(await call<Intake>(`${base}/intake/turn`, { method: 'POST', json: { text: said } }))
      setText('')
    })
  }

  return (
    <section aria-labelledby="interview-h" className="mt-8" data-tour="factory-interview">
      <h2 id="interview-h" className="text-xl font-medium text-ink">
        1. Interview
      </h2>
      <p className="mt-1 text-sm text-muted">{intake.notice}</p>

      <div data-tour="factory-checklist" className="mt-4 rounded-xl border border-line bg-white p-4">
        <div className="flex items-center justify-between gap-3 text-sm">
          <span className="font-medium text-ink">Topics covered</span>
          <span data-testid="checklist-count">
            {covered} of {intake.checklist.length}
          </span>
        </div>
        <div
          role="progressbar"
          aria-label="Topics covered"
          aria-valuemin={0}
          aria-valuemax={intake.checklist.length}
          aria-valuenow={covered}
          className="mt-2 h-2 overflow-hidden rounded-full bg-mist"
        >
          <div className="h-full bg-violet-600 transition-[width]" style={{ width: `${(covered / intake.checklist.length) * 100}%` }} />
        </div>
        <ul className="mt-3 grid gap-x-4 gap-y-1.5 text-sm sm:grid-cols-2" aria-label="Interview topics">
          {intake.checklist.map((c) => (
            <li key={c.key} className="flex items-start gap-2" data-status={c.status}>
              {c.status === 'answered' ? (
                <Check className="mt-0.5 size-4 shrink-0 text-ok" aria-hidden />
              ) : c.status === 'not_applicable' ? (
                <MinusCircle className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden />
              ) : (
                <Circle className="mt-0.5 size-4 shrink-0 text-muted" aria-hidden />
              )}
              <span>
                {c.label}
                <span className="sr-only">{c.status === 'answered' ? ': covered' : c.status === 'not_applicable' ? ': not applicable' : ': still open'}</span>
              </span>
            </li>
          ))}
        </ul>
      </div>

      <div role="log" aria-label="Interview conversation" aria-live="polite" className="mt-4 space-y-2">
        {intake.transcript.map((m, i) => (
          <p
            key={i}
            data-who={m.who}
            className={`max-w-[92%] rounded-2xl px-4 py-2.5 text-sm leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere] ${m.who === 'client' ? 'ml-auto bg-violet-600 text-white' : 'bg-lilac-100 text-ink'}`}
          >
            <span className="sr-only">{m.who === 'client' ? 'You: ' : 'Analyst: '}</span>
            {m.text}
          </p>
        ))}
      </div>
      {intake.paused && intake.message && (
        <div className="mt-3">
          <Notice tone="warn">{intake.message}</Notice>
        </div>
      )}
      {(send.error || confirm.error) && (
        <div className="mt-3" role="alert">
          <Notice tone="error">{send.error ?? confirm.error}</Notice>
        </div>
      )}

      {!done && (
        <form
          className="mt-4"
          onSubmit={(e) => {
            e.preventDefault()
            submit()
          }}
        >
          <label htmlFor="intake-message" className="text-sm font-medium text-ink">
            Your answer
          </label>
          <Textarea
            id="intake-message"
            className="mt-1"
            value={text}
            maxLength={4000}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                submit()
              }
            }}
            disabled={intake.phase === 'capped'}
          />
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <Button type="submit" disabled={send.busy || !text.trim() || intake.phase === 'capped'}>
              {send.busy ? 'Waiting for the analyst...' : 'Send'}
            </Button>
            <span className="text-xs text-muted">
              {intake.turns_used} of {intake.turns_max} messages used
            </span>
          </div>
        </form>
      )}

      <div data-tour="factory-confirm" className="mt-4 flex flex-wrap items-center gap-3">
        <Button
          type="button"
          variant={done ? 'outline' : 'default'}
          disabled={Boolean(reason) || confirm.busy}
          aria-describedby="confirm-reason"
          onClick={() =>
            void confirm.run(async () => {
              await call(`${base}/intake/confirm`, { method: 'POST' })
              await onConfirmed()
            })
          }
        >
          That&rsquo;s all
        </Button>
        <p id="confirm-reason" className="min-w-0 flex-1 text-sm text-muted">
          {reason || 'Every topic is covered. Press the button to end the interview.'}
        </p>
      </div>
    </section>
  )
}

// --- the PRD ---------------------------------------------------------------------------------------------------

function Requirements({ base, intake, prd, setPrd }: { base: string; intake: Intake; prd: Prd; setPrd: (p: Prd) => void }) {
  const draft = useAction()
  const finalize = useAction()
  const active = prd.requirements.filter((r) => r.status === 'active')
  const retired = prd.requirements.filter((r) => r.status === 'retired')

  return (
    <section aria-labelledby="prd-h" className="mt-10" data-tour="factory-prd">
      <h2 id="prd-h" className="text-xl font-medium text-ink">
        2. Requirements (PRD)
      </h2>
      {!prd.intake_confirmed ? (
        <p className="mt-2 rounded-xl border border-dashed border-line p-4 text-sm text-muted">{prd.draft_blocked_reason}</p>
      ) : (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <Button
              type="button"
              variant={prd.has_prd ? 'outline' : 'default'}
              disabled={draft.busy || intake.phase !== 'confirmed'}
              onClick={() => void draft.run(async () => setPrd(await call<Prd>(`${base}/prd/draft`, { method: 'POST' })))}
            >
              {draft.busy ? 'The analyst is drafting...' : prd.has_prd ? 'Draft again from the interview' : 'Draft the PRD'}
            </Button>
            {prd.has_prd && (
              <span className="text-xs text-muted">Drafting again keeps requirement numbers and reopens the sign-off.</span>
            )}
          </div>
          {prd.paused && prd.message && (
            <div className="mt-3">
              <Notice tone="warn">{prd.message}</Notice>
            </div>
          )}
          {draft.error && (
            <div className="mt-3" role="alert">
              <Notice tone="error">{draft.error}</Notice>
            </div>
          )}
        </>
      )}

      {prd.has_prd && (
        <>
          {prd.questions.length > 0 && <Questions base={base} questions={prd.questions} setPrd={setPrd} />}

          <h3 className="mt-6 font-medium text-ink">What will be built</h3>
          <ul className="mt-2 space-y-3" aria-label="Requirements">
            {active.map((r) => (
              <RequirementCard key={r.id} base={base} req={r} setPrd={setPrd} />
            ))}
          </ul>
          {prd.assumptions.length > 0 && (
            <>
              <h3 className="mt-6 font-medium text-ink">What we assumed</h3>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm [overflow-wrap:anywhere]">
                {prd.assumptions.map((a) => (
                  <li key={a.id}>
                    <span className="text-muted">{a.id}</span> {a.text}
                  </li>
                ))}
              </ul>
            </>
          )}
          {retired.length > 0 && (
            <>
              <h3 className="mt-6 font-medium text-ink">No longer included</h3>
              <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-muted">
                {retired.map((r) => (
                  <li key={r.id}>
                    {r.id} {r.title}
                    {r.retired_reason ? ` (${r.retired_reason})` : ''}
                  </li>
                ))}
              </ul>
            </>
          )}

          <div data-tour="factory-finalize" className="mt-6 flex flex-wrap items-center gap-3">
            <Button
              type="button"
              disabled={Boolean(prd.finalize_blocked_reason) || finalize.busy}
              aria-describedby="finalize-reason"
              onClick={() => void finalize.run(async () => setPrd(await call<Prd>(`${base}/prd/finalize`, { method: 'POST' })))}
            >
              Finalize the PRD
            </Button>
            <p id="finalize-reason" className="min-w-0 flex-1 text-sm text-muted">
              {prd.finalize_blocked_reason || 'Nothing is left open. Finalizing freezes this version so you can sign it.'}
            </p>
          </div>
          {finalize.error && (
            <div className="mt-3" role="alert">
              <Notice tone="error">{finalize.error}</Notice>
            </div>
          )}
        </>
      )}
    </section>
  )
}

function Questions({ base, questions, setPrd }: { base: string; questions: Question[]; setPrd: (p: Prd) => void }) {
  return (
    <div data-tour="factory-questions" className="mt-5">
      <h3 className="font-medium text-ink">Questions for you</h3>
      <ul className="mt-2 space-y-2" aria-label="Open questions">
        {questions.map((q) => (
          <QuestionRow key={q.id} base={base} q={q} setPrd={setPrd} />
        ))}
      </ul>
    </div>
  )
}

function QuestionRow({ base, q, setPrd }: { base: string; q: Question; setPrd: (p: Prd) => void }) {
  const [answer, setAnswer] = useState('')
  const act = useAction()
  if (q.status === 'resolved') {
    return (
      <li className="rounded-xl border border-line bg-white p-3 text-sm" data-question={q.id} data-status="resolved">
        <p className="[overflow-wrap:anywhere]">
          <span className="text-muted">{q.id}</span> {q.text}
        </p>
        <p className="mt-1 text-muted [overflow-wrap:anywhere]">Your answer: {q.answer}</p>
      </li>
    )
  }
  return (
    <li className="rounded-xl border border-rose-200 bg-rose-100/40 p-3 text-sm" data-question={q.id} data-status="open">
      <p className="[overflow-wrap:anywhere]">
        <Badge variant="outline" className="mr-1.5">
          NEEDS CLARIFICATION
        </Badge>
        <span className="text-muted">{q.id}</span> {q.text}
      </p>
      <form
        className="mt-2 flex flex-col gap-2 sm:flex-row"
        onSubmit={(e) => {
          e.preventDefault()
          if (!answer.trim()) return
          void act.run(async () => setPrd(await call<Prd>(`${base}/prd/questions/${q.id}/answer`, { method: 'POST', json: { answer: answer.trim() } })))
        }}
      >
        <label htmlFor={`answer-${q.id}`} className="sr-only">
          Answer to {q.id}
        </label>
        <Input id={`answer-${q.id}`} value={answer} maxLength={2000} onChange={(e) => setAnswer(e.target.value)} placeholder="Your answer" />
        <Button type="submit" size="sm" disabled={act.busy || !answer.trim()}>
          Answer {q.id}
        </Button>
      </form>
      {act.error && <p role="alert" className="mt-1 text-danger">{act.error}</p>}
    </li>
  )
}

function RequirementCard({ base, req, setPrd }: { base: string; req: Requirement; setPrd: (p: Prd) => void }) {
  const retire = useAction()
  return (
    <li className="rounded-xl border border-line bg-white p-4" data-requirement={req.id}>
      <div className="flex items-start justify-between gap-3">
        <h4 className="font-medium [overflow-wrap:anywhere] text-ink">
          <span className="mr-1.5 rounded bg-mist px-1.5 py-0.5 text-xs">{req.id}</span>{' '}
          {req.title}
        </h4>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          disabled={retire.busy}
          aria-label={`Remove ${req.id} from the project`}
          onClick={() => void retire.run(async () => setPrd(await call<Prd>(`${base}/prd/requirements/${req.id}/retire`, { method: 'POST', json: { reason: 'Removed by the owner' } })))}
        >
          Remove
        </Button>
      </div>
      {req.description && <p className="mt-1 text-sm leading-relaxed [overflow-wrap:anywhere] text-body">{req.description}</p>}
      {req.scenarios.length > 0 && (
        <details className="mt-2 text-sm">
          <summary className="cursor-pointer text-violet-700">How we will check it ({req.scenarios.length})</summary>
          <ul className="mt-2 space-y-2">
            {req.scenarios.map((s, i) => (
              <li key={i} className="rounded-lg bg-canvas p-2.5">
                <p className="font-medium">{s.title}</p>
                {(['given', 'when', 'then'] as const).flatMap((k) => s[k].map((step, j) => (
                  <p key={`${k}${j}`} className="[overflow-wrap:anywhere]">
                    <span className="text-muted">{j === 0 ? k[0].toUpperCase() + k.slice(1) : 'And'}</span> {step}
                  </p>
                )))}
              </li>
            ))}
          </ul>
        </details>
      )}
      {retire.error && <p role="alert" className="mt-1 text-sm text-danger">{retire.error}</p>}
    </li>
  )
}

// --- the sign-off ----------------------------------------------------------------------------------------------

function SignOff({ base, prd, setPrd }: { base: string; prd: Prd; setPrd: (p: Prd) => void }) {
  const { me } = useSession()
  const act = useAction()
  const b = prd.baseline
  const approved = b.state === 'approved'
  const reason = prd.approve_blocked_reason || (b.state === 'awaiting' || b.state === 'stale' ? '' : 'Nothing to sign yet.')

  function approve() {
    void act.run(async () => {
      await call(`${base}/approvals/prd-baseline`, { method: 'POST', json: { decision: 'approved', content_hash: b.content_hash } })
      setPrd(await call<Prd>(`${base}/prd`))
    })
  }

  return (
    <section aria-labelledby="signoff-h" className="mt-10 mb-8" data-tour="factory-approve">
      <h2 id="signoff-h" className="text-xl font-medium text-ink">
        3. Sign-off
      </h2>
      {b.state === 'stale' && (
        <div className="mt-3" role="alert" data-testid="stale-banner">
          <Notice tone="warn">
            You signed an earlier version, but the PRD has changed since. That signature no longer counts. Read the new version, finalize it and sign
            it again.
          </Notice>
        </div>
      )}
      {approved ? (
        <div className="mt-3 rounded-xl border border-ok/40 bg-white p-4" data-testid="approval-record">
          <p className="font-medium text-ink">PRD approved</p>
          <dl className="mt-2 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-3">
            <div>
              <dt className="text-muted">Approved by</dt>
              <dd>{b.approved_by_person_id && b.approved_by_person_id === me?.person.id ? `${me.person.name} (you)` : 'The owner'}</dd>
            </div>
            <div>
              <dt className="text-muted">When</dt>
              <dd>{formatWhen(b.decided_at)}</dd>
            </div>
            <div>
              <dt className="text-muted">Version</dt>
              <dd>
                {b.version} · <code title={b.content_hash}>{shortHash(b.content_hash)}</code>
              </dd>
            </div>
          </dl>
          <p className="mt-2 text-sm text-muted">If the PRD changes, this approval stops counting and you sign the new version.</p>
        </div>
      ) : (
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <Button type="button" disabled={Boolean(reason) || act.busy} aria-describedby="approve-reason" onClick={approve}>
            Approve this PRD
          </Button>
          <p id="approve-reason" className="min-w-0 flex-1 text-sm text-muted">
            {reason || `You are signing version ${b.version} (${shortHash(b.content_hash)}). It is stored with your name and the time.`}
          </p>
        </div>
      )}
      {act.error && (
        <div className="mt-3" role="alert">
          <Notice tone="error">{act.error}</Notice>
        </div>
      )}
    </section>
  )
}
