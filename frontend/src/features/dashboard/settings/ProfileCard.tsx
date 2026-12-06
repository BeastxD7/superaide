'use client'

import { useEffect, useState } from 'react'
import { Notice } from '@/components/site'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { ResponsiveGrid } from '@/components/layout'
import { call } from '@/lib/api'
import { errorMessage } from '@/lib/action'
import { lastChangedText } from '@/features/dashboard/settings/settings-audit'
import { cn } from '@/lib/utils'

type ProfileKey = 'strict' | 'standard' | 'relaxed'
type Profile = { key: ProfileKey; label: string; summary: string; example: string; settings: Record<string, boolean> }
type View = {
  profile: ProfileKey | null
  default_for_new: ProfileKey
  profiles: Profile[]
  table: { knob: string; label: string; strict: boolean; standard: boolean; relaxed: boolean }[]
  floors: string[]
  effective: { knob: string; label: string; value: boolean; source: 'operator' | 'profile' | 'server' }[]
  last_changed: { by: 'you'; at: string } | null
}

const SOURCE: Record<string, string> = {
  profile: 'from your profile',
  operator: 'set by the server operator',
  server: 'server default (you have not chosen)',
}
const show = (v: boolean) => (v ? 'on' : 'off')

// One choice for how careful Ava should be (#406): strict, standard or relaxed, each with a plain explanation and an
// example. The individual switches are listed under "Advanced" with who decides each one; the floors (who someone is,
// who may see what, the need for your yes) are not in any profile.
export function ProfileCard({ name }: { name: string }) {
  const [view, setView] = useState<View | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    call<View>('/profile')
      .then((v) => live && setView(v))
      .catch((e) => live && setProblem(errorMessage(e)))
    return () => {
      live = false
    }
  }, [])

  async function choose(key: ProfileKey) {
    setBusy(true)
    setProblem(null)
    setSaved(null)
    try {
      const next = await call<View>('/profile', { method: 'PUT', json: { profile: key } })
      setView(next)
      setSaved(`Saved: ${next.profiles.find((p) => p.key === key)?.label}.`)
    } catch (e) {
      setProblem(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (!view) return problem ? <Notice tone="error">{problem}</Notice> : null
  return (
    <Card id="profile" data-tour="settings-profile">
      <CardHeader>
        <CardTitle>How careful should {name} be?</CardTitle>
        <CardDescription>
          One choice sets the extra checks for you. {name} always asks before she sends or changes anything, and who may see
          what never loosens, whichever you pick.
          {view.profile === null && ` You have not chosen yet, so ${name} follows the server's defaults (like Relaxed).`}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {problem && <Notice tone="error">{problem}</Notice>}
        <ResponsiveGrid min="16rem" role="radiogroup" aria-label="Settings profile">
          {view.profiles.map((p) => {
            const on = view.profile === p.key
            return (
              <label
                key={p.key}
                className={cn(
                  'flex min-h-11 min-w-0 cursor-pointer flex-col gap-2 rounded-xl border p-4 text-sm',
                  on ? 'border-violet-500 bg-mist' : 'border-line bg-white',
                )}
              >
                <span className="flex flex-wrap items-center gap-2 text-[15px] font-medium text-ink">
                  <input
                    type="radio"
                    name="settings-profile"
                    value={p.key}
                    checked={on}
                    disabled={busy}
                    onChange={() => void choose(p.key)}
                    className="size-4 accent-violet-600"
                  />
                  {p.label}
                  {p.key === view.default_for_new && <Badge variant="secondary">Recommended</Badge>}
                </span>
                <span className="text-body">{p.summary}</span>
                <span className="rounded-lg bg-mist px-2.5 py-1.5 text-[13px] text-muted">
                  <span className="font-medium text-ink">For example:</span> {p.example}
                </span>
              </label>
            )
          })}
        </ResponsiveGrid>
        <p role="status" className="min-h-4 text-xs text-emerald-700">
          {saved}
        </p>
        {view.last_changed && <p className="text-xs text-muted">{lastChangedText(view.last_changed)}</p>}
        <details className="rounded-xl border border-line bg-white" data-testid="profile-advanced">
          <summary className="min-h-11 cursor-pointer px-4 py-3 text-sm font-medium text-ink">Advanced: every switch and who decides it</summary>
          <div className="overflow-x-auto px-4 pb-4">
            <table className="w-full text-left text-xs sm:text-sm">
              <caption className="sr-only">What each profile sets and what is in force now</caption>
              <thead>
                <tr className="text-muted">
                  <th scope="col" className="py-2 pr-2 font-medium">Switch</th>
                  {view.profiles.map((p) => (
                    <th key={p.key} scope="col" className="px-1 py-2 sm:px-2 font-medium">{p.label}</th>
                  ))}
                  <th scope="col" className="py-2 pl-2 font-medium">In force now</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {view.table.map((r) => {
                  const eff = view.effective.find((e) => e.knob === r.knob)
                  return (
                    <tr key={r.knob}>
                      <th scope="row" className="py-2 pr-2 font-normal text-ink">{r.label}</th>
                      <td className="px-1 py-2 sm:px-2">{show(r.strict)}</td>
                      <td className="px-1 py-2 sm:px-2">{show(r.standard)}</td>
                      <td className="px-1 py-2 sm:px-2">{show(r.relaxed)}</td>
                      <td className="py-2 pl-2">
                        {eff && (
                          <>
                            <span className="text-ink">{show(eff.value)}</span>{' '}
                            <span className="text-xs text-muted">{SOURCE[eff.source]}</span>
                          </>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            <p className="mt-3 text-sm font-medium text-ink">No profile can change these</p>
            <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-body">
              {view.floors.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
            <p className="mt-3 text-xs text-muted">
              The server operator can turn a single check on in the server settings; a profile never switches that off, and it
              is marked here.
            </p>
          </div>
        </details>
      </CardContent>
    </Card>
  )
}
