'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Notice } from '@/components/site'
import { Button } from '@/components/ui/button'
import { capabilityHref } from '@/features/dashboard/capabilities/registry'
import { SettingsSection } from '@/features/dashboard/settings/SettingsSection'
import { call, type HomeDevices as Devices, type HomeStatus } from '@/lib/api'
import { errorMessage } from '@/lib/action'

// Which devices Ava may see and which actions she may ask to run. Empty means nothing; every action still waits for the owner's yes.
export function HomeDevices({ name }: { name: string }) {
  const [status, setStatus] = useState<HomeStatus | null>(null)
  const [found, setFound] = useState<Devices | null>(null)
  const [entities, setEntities] = useState<string[]>([])
  const [services, setServices] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    call<HomeStatus>('/homeassistant')
      .then(async (s) => {
        if (!live) return
        setStatus(s)
        setEntities(s.entities)
        setServices(s.services)
        if (s.connected && s.available) setFound(await call<Devices>('/homeassistant/devices'))
      })
      .catch((e) => live && setProblem(errorMessage(e)))
    return () => {
      live = false
    }
  }, [])

  const toggle = (list: string[], set: (v: string[]) => void, item: string) =>
    set(list.includes(item) ? list.filter((x) => x !== item) : [...list, item])

  async function save() {
    setBusy(true)
    setProblem(null)
    setSaved(false)
    try {
      setStatus(await call<HomeStatus>('/homeassistant/allowlist', { method: 'PUT', json: { entities, services } }))
      setSaved(true)
    } catch (e) {
      setProblem(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  if (!status) return problem ? <Notice tone="error">{problem}</Notice> : null
  if (!status.connected || !status.available)
    return (
      <Notice tone="warn">
        Home Assistant isn&apos;t connected yet, so there is nothing to choose here.{' '}
        <Link href={capabilityHref('homeassistant')} className="font-medium underline">
          Connect it on the Home Assistant overview
        </Link>
        .
      </Notice>
    )
  return (
    <section role="group" aria-label="Devices and actions" className="min-w-0 space-y-4">
      {problem && <Notice tone="error">{problem}</Notice>}
      {saved && (
        <p role="status" className="text-xs text-emerald-700">
          Devices and actions saved.
        </p>
      )}
      <SettingsSection title="Devices" description={`${name} can see only the devices you tick. None is ticked until you choose.`}>
        {!found ? (
          <p className="text-sm text-muted">Looking in your Home Assistant…</p>
        ) : found.entities.length === 0 ? (
          <p className="text-sm text-muted">Your Home Assistant has no devices {name} could be given.</p>
        ) : (
          <ul className="grid gap-1 sm:grid-cols-2">
            {found.entities.map((e) => (
              <li key={e.entity_id}>
                <label className="flex min-h-11 items-center gap-2 text-sm text-body">
                  <input
                    type="checkbox"
                    className="size-5 accent-violet-600"
                    checked={entities.includes(e.entity_id)}
                    onChange={() => toggle(entities, setEntities, e.entity_id)}
                  />
                  <span className="min-w-0 break-words">
                    {e.name} <span className="text-xs text-muted">{e.entity_id}</span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        )}
      </SettingsSection>
      <SettingsSection
        title="Actions"
        description={`${name} may ask for only the actions you tick, on devices of the same kind. Each request waits for your yes. Locks, garage doors, alarms and scripts are never possible.`}
      >
        <ul className="grid gap-1 sm:grid-cols-2">
          {(found?.services ?? []).map((s) => (
            <li key={s.service}>
              <label className="flex min-h-11 items-center gap-2 text-sm text-body">
                <input
                  type="checkbox"
                  className="size-5 accent-violet-600"
                  checked={services.includes(s.service)}
                  onChange={() => toggle(services, setServices, s.service)}
                />
                {s.label}
              </label>
            </li>
          ))}
        </ul>
      </SettingsSection>
      <Button disabled={busy || !found} onClick={() => void save()}>
        Save devices and actions
      </Button>
    </section>
  )
}
