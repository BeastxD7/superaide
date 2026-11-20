'use client'

import { PageContainer, PageHeader } from '@/components/layout'
import { ConnectorSettings } from '@/features/dashboard/connections/ConnectorSettings'
import { useState, type FormEvent } from 'react'
import { Loadable } from '@/components/load-state'
import { ConfirmAction } from '@/components/confirm-action'
import { Notice } from '@/components/site'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { AskLinkCard } from '@/features/ask/AskLinkCard'
import { ProfileCard } from '@/features/dashboard/settings/ProfileCard'
import { AccessLogCard } from '@/features/dashboard/settings/AccessLogCard'
import { CHANNEL_LABEL, DIGEST_LABEL, useAppData } from '@/features/dashboard/data'
import { ToneCard } from '@/features/dashboard/briefing/ToneCard'
import { ReceptionistCard } from '@/features/reception/ReceptionistCard'
import { TryAsVisitor } from '@/features/reception/TryAsVisitor'
import { AppError, auth, type Preferences } from '@/lib/api'
import { useSession } from '@/lib/session-context'
import { PWA_ENABLED } from '@/lib/flags'
import { TourCard } from '@/features/tour/TourCard'
import { pushSupported, turnOnNotifications } from '@/features/pwa/push'

export function SettingsPage() {
  const { account, me } = useSession()
  const prefs = useAppData<Preferences>('/preferences')
  if (!account || !me) return null
  const name = me.agent.name

  return (
    <PageContainer width="list">
        <PageHeader title="Settings" description={`Your account, and the rules ${name} works by.`} />

        <div className="mt-4">
          <ProfileCard name={name} />
        </div>

        <div className="mt-4 grid items-start gap-4 @4xl/page:grid-cols-2">
        <div className="min-w-0 space-y-4">
        <Card data-tour="settings-account">
          <CardHeader>
            <CardTitle>Account</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="grid gap-3 text-sm sm:grid-cols-[10rem_1fr]">
              <dt className="text-muted">Name</dt>
              <dd className="text-ink [overflow-wrap:anywhere]">{account.user.name}</dd>
              <dt className="text-muted">Email</dt>
              <dd className="text-ink [overflow-wrap:anywhere]">
                {account.user.email} <VerifiedBadge verified={account.user.email_verified} />
              </dd>
              <dt className="text-muted">Member since</dt>
              <dd className="text-ink">{new Date(account.user.created_at).toLocaleDateString(undefined, { dateStyle: 'long' })}</dd>
            </dl>
          </CardContent>
        </Card>

        <EmailCard current={account.user.email} />

        <PasswordCard />

        {PWA_ENABLED && <NotificationsCard name={name} />}

        </div>
        <div className="min-w-0 space-y-4">
        <ConnectorSettings path="retention" title="Reminders and approvals" anchor="retention" />

        <Card data-tour="settings-rules">
          <CardHeader>
            <CardTitle>Your rules</CardTitle>
            <CardDescription>What you told {name} in your introduction.</CardDescription>
          </CardHeader>
          <CardContent>
            <Loadable state={prefs} what="your rules">
              {(rules) => (
                <dl className="grid gap-3 text-sm sm:grid-cols-[10rem_1fr]">
                  <dt className="text-muted">Interrupt me for</dt>
                  <dd className="text-ink [overflow-wrap:anywhere]">{rules.urgent_topics.join('; ') || 'Nothing yet'}</dd>
                  <dt className="text-muted">Reach me</dt>
                  <dd className="text-ink">{CHANNEL_LABEL[rules.interrupt_channel] ?? rules.interrupt_channel}</dd>
                  <dt className="text-muted">Quiet hours</dt>
                  <dd className="text-ink">
                    {rules.quiet_start}–{rules.quiet_end} ({rules.timezone})
                    {rules.vip_breaks_quiet ? ', VIPs can break through' : ''}
                  </dd>
                  <dt className="text-muted">Digest</dt>
                  <dd className="text-ink">{DIGEST_LABEL[rules.digest] ?? rules.digest}</dd>
                  <dt className="text-muted">Others may know</dt>
                  <dd className="text-ink [overflow-wrap:anywhere]">{rules.shareable.map((s) => s.label).join('; ') || 'Nothing beyond your name'}</dd>
                  <dt className="text-muted">Never share</dt>
                  <dd className="text-ink [overflow-wrap:anywhere]">{rules.never_share || 'Nothing listed'}</dd>
                </dl>
              )}
            </Loadable>
          </CardContent>
        </Card>

        <ToneCard agentName={name} />
        <ReceptionistCard agentName={name} />
        <TryAsVisitor agentName={name} />
        <AskLinkCard />

        <AccessLogCard name={name} />

        <TourCard />
        </div>
        </div>
    </PageContainer>
  )
}

// Whether the address was confirmed from the emailed link, with a way to get the link again.
function VerifiedBadge({ verified }: { verified?: boolean }) {
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | 'failed'>('idle')
  if (verified === undefined) return null
  if (verified) return <span className="ml-1 rounded-full bg-mist px-2 py-0.5 text-xs text-body">Verified</span>
  async function again() {
    setState('sending')
    try {
      await auth.sendVerification()
      setState('sent')
    } catch {
      setState('failed')
    }
  }
  return (
    <span className="ml-1 inline-flex flex-wrap items-center gap-2 text-xs">
      <span className="rounded-full bg-rose-100 px-2 py-0.5 text-[#6b3d06]">Not verified</span>
      <Button type="button" size="sm" variant="outline" disabled={state === 'sending' || state === 'sent'} onClick={() => void again()}>
        Send the link again
      </Button>
      <span role="status" className="text-muted">
        {state === 'sent' && 'Sent. Check your inbox.'}
        {state === 'failed' && "That didn't go through. Try again in a minute."}
      </span>
    </span>
  )
}

function EmailCard({ current }: { current: string }) {
  const { refresh } = useSession()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ tone: 'info' | 'error'; text: string } | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setResult(null)
    try {
      const changed = await auth.changeEmail(email, password)
      setEmail('')
      setPassword('')
      await refresh()
      setResult({
        tone: 'info',
        text: `Your email is now ${changed.user.email}. We sent a link there: open it to confirm the address.`,
      })
    } catch (err) {
      setResult({ tone: 'error', text: err instanceof AppError ? err.message : String(err) })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Change email</CardTitle>
        <CardDescription>
          You sign in with {current}. After changing it, confirm the new address from the link we send there.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="grid gap-4 sm:max-w-sm" aria-label="Change email">
          <div className="grid gap-1.5">
            <Label htmlFor="new-email">New email</Label>
            <Input id="new-email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="email-password">Password</Label>
            <Input
              id="email-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>
          <div>
            <Button type="submit" disabled={busy || !email || !password}>
              Change email
            </Button>
          </div>
          {result && <Notice tone={result.tone}>{result.text}</Notice>}
        </form>
      </CardContent>
    </Card>
  )
}

function PasswordCard() {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ tone: 'info' | 'error'; text: string } | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setResult(null)
    try {
      await auth.changePassword(current, next)
      setCurrent('')
      setNext('')
      setResult({ tone: 'info', text: 'Password changed. Your other devices have been signed out.' })
    } catch (err) {
      setResult({ tone: 'error', text: err instanceof AppError ? err.message : String(err) })
    } finally {
      setBusy(false)
    }
  }

  async function everywhere() {
    setResult(null)
    try {
      await auth.logoutEverywhere()
      window.location.assign('/login')
    } catch (err) {
      setResult({ tone: 'error', text: err instanceof AppError ? err.message : String(err) })
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Password and sign-in</CardTitle>
        <CardDescription>Changing your password signs out your other devices.</CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="grid gap-4 sm:max-w-sm">
          <div className="grid gap-1.5">
            <Label htmlFor="current-password">Current password</Label>
            <Input id="current-password" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="new-password">New password</Label>
            <Input id="new-password" type="password" autoComplete="new-password" minLength={10} value={next} onChange={(e) => setNext(e.target.value)} required />
            <p className="text-xs text-muted">At least 10 characters. A few unrelated words work well.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={busy || !current || !next}>
              Change password
            </Button>
            <ConfirmAction
              label="Sign out everywhere"
              confirmLabel="Yes, sign out everywhere"
              question="This signs you out on every device, including this one."
              onConfirm={everywhere}
            />
          </div>
          {result && <Notice tone={result.tone}>{result.text}</Notice>}
        </form>
      </CardContent>
    </Card>
  )
}

// Browser notifications (ADR 0011), only when the installable-app flag is on. The permission prompt needs a tap.
function NotificationsCard({ name }: { name: string }) {
  const [state, setState] = useState<'idle' | 'busy' | 'on' | 'denied' | 'unavailable'>('idle')
  const supported = typeof window !== 'undefined' && pushSupported()
  const granted = typeof Notification !== 'undefined' && Notification.permission === 'granted'
  return (
    <Card>
      <CardHeader>
        <CardTitle>Notifications</CardTitle>
        <CardDescription>Get a notification on this device when {name} needs you.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {!supported ? (
          <p className="text-sm text-muted">This browser can&apos;t show notifications. On an iPhone, add Superaide to your Home Screen first.</p>
        ) : state === 'on' || (state === 'idle' && granted) ? (
          <p className="text-sm text-ink" role="status">Notifications are on for this device.</p>
        ) : (
          <Button
            disabled={state === 'busy'}
            onClick={async () => {
              setState('busy')
              setState(await turnOnNotifications())
            }}
          >
            {state === 'busy' ? 'Turning on…' : 'Turn on notifications'}
          </Button>
        )}
        {state === 'denied' && <Notice tone="warn">Notifications are blocked for this site. Allow them in your browser settings, then try again.</Notice>}
        {state === 'unavailable' && <Notice tone="error">Notifications could not be turned on right now. Try again later.</Notice>}
      </CardContent>
    </Card>
  )
}
