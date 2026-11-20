'use client'

import { useEffect, useState } from 'react'
import { Notice } from '@/components/site'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { call, type HomeStatus } from '@/lib/api'
import { errorMessage } from '@/lib/action'

// The Home Assistant capability's connection: the address of the owner's own install and a long-lived access token.
// The token goes to the vault and is never shown again; this page only ever sees a hint of the address.
export function HomePanel({ name }: { name: string }) {
  const [status, setStatus] = useState<HomeStatus | null>(null)
  const [url, setUrl] = useState('')
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    call<HomeStatus>('/homeassistant')
      .then((s) => live && setStatus(s))
      .catch((e) => live && setProblem(errorMessage(e)))
    return () => {
      live = false
    }
  }, [])

  async function connect() {
    setBusy(true)
    setProblem(null)
    try {
      setStatus(await call<HomeStatus>('/homeassistant/connect', { method: 'POST', json: { url, token } }))
      setToken('')
    } catch (e) {
      setProblem(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  async function disconnect() {
    setBusy(true)
    setProblem(null)
    try {
      setStatus(await call<HomeStatus>('/homeassistant/disconnect', { method: 'POST', json: {} }))
    } catch (e) {
      setProblem(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (!status) return problem ? <Notice tone="error">{problem}</Notice> : null
  return (
    <div id="homeassistant" className="mt-3 space-y-2 rounded-lg bg-mist p-3 text-sm" role="group" aria-label="Home Assistant connection">
      {problem && <Notice tone="error">{problem}</Notice>}
      {!status.available ? (
        <p className="text-body">Home Assistant needs a self-hosted Superaide: a hosted server can&apos;t reach the devices in your home.</p>
      ) : status.connected ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-body">
            Connected to {status.address}. {status.entities.length ? `${name} can see ${status.entities.length} device${status.entities.length === 1 ? '' : 's'}.` : `Choose the devices ${name} may see on the Devices page.`}
          </p>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void disconnect()}>
            Disconnect
          </Button>
        </div>
      ) : (
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault()
            void connect()
          }}
        >
          <p className="text-body">
            Give the address of your own Home Assistant (for example http://homeassistant.local:8123) and a long-lived access token from your Home Assistant profile.
          </p>
          <label className="block text-xs font-medium text-body">
            Home Assistant address
            <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="http://homeassistant.local:8123" inputMode="url" autoComplete="off" required />
          </label>
          <label className="block text-xs font-medium text-body">
            Long-lived access token
            <Input value={token} onChange={(e) => setToken(e.target.value)} type="password" autoComplete="off" required minLength={20} />
          </label>
          <Button size="sm" type="submit" disabled={busy || !url || token.length < 20}>
            Connect Home Assistant
          </Button>
        </form>
      )}
    </div>
  )
}
