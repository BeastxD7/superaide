'use client'

import { Factory, Plus } from 'lucide-react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useState, type FormEvent } from 'react'
import { PageContainer, PageHeader } from '@/components/layout'
import { LoadError, Loading } from '@/components/load-state'
import { Notice } from '@/components/site'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { STAGE_LABEL, type Intake, type ProjectPage } from '@/features/dashboard/factory/model'
import { useAction } from '@/lib/action'
import { call } from '@/lib/api'
import { formatDay } from '@/lib/dates'
import { useResource } from '@/lib/use-resource'

// The software factory, phase 1: discovery and a signed-off PRD (ADR 0017). Planning, building and review do not
// exist yet and the page says so.
export function FactoryPage() {
  const router = useRouter()
  const { data, error, reload } = useResource<ProjectPage>('/factory/projects')
  const [name, setName] = useState('')
  const start = useAction()

  function create(e: FormEvent) {
    e.preventDefault()
    if (!name.trim()) return
    void start.run(async () => {
      const made = await call<Intake>('/factory/projects', { method: 'POST', json: { name: name.trim() } })
      router.push(`/dashboard/factory/${made.project_id}`)
    })
  }

  return (
    <PageContainer width="reading">
      <PageHeader title="Software factory" description="Tell the analyst what you need built. You get a plain-language requirements document (PRD) that you read, answer the open questions in, and sign." />
      <div data-tour="factory-start" className="mt-6">
        <form onSubmit={create} className="flex flex-col gap-2 sm:flex-row sm:items-end">
          <div className="min-w-0 flex-1">
            <label htmlFor="project-name" className="text-sm font-medium text-ink">
              Project name
            </label>
            <Input id="project-name" className="mt-1" value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="Delivery dispatch board" />
          </div>
          <Button type="submit" disabled={start.busy || !name.trim()}>
            <Plus aria-hidden /> Start a project
          </Button>
        </form>
        {start.error && (
          <div className="mt-3">
            <Notice tone="error">{start.error}</Notice>
          </div>
        )}
      </div>
      <p className="mt-4 text-sm text-muted">
        Available now: the interview and the signed-off PRD. Not built yet: the plan, the build in a sandbox and the pull request. Nothing here
        spends money on building anything.
      </p>

      <h2 className="mt-8 text-lg font-medium text-ink">Your projects</h2>
      <div data-tour="factory-projects" className="mt-3">
        {error && !data ? (
          <LoadError what="your projects" error={error} onRetry={reload} />
        ) : !data ? (
          <Loading />
        ) : data.items.length === 0 ? (
          <p className="rounded-xl border border-dashed border-line p-6 text-center text-sm text-muted">No projects yet. Start one above.</p>
        ) : (
          <ul className="space-y-2" aria-label="Projects">
            {data.items.map((p) => (
              <li key={p.project_id}>
                <Link
                  href={`/dashboard/factory/${p.project_id}`}
                  className="flex items-center gap-3 rounded-xl border border-line bg-white p-4 hover:border-violet-400 focus-visible:ring-2 focus-visible:ring-violet-400 focus-visible:outline-none"
                >
                  <Factory className="size-5 shrink-0 text-violet-700" aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium [overflow-wrap:anywhere] text-ink">{p.name}</span>
                    <span className="block text-sm text-muted">Started {formatDay(p.created_at)}</span>
                  </span>
                  <Badge variant={p.stage === 'approved' ? 'default' : 'secondary'}>{STAGE_LABEL[p.stage]}</Badge>
                </Link>
              </li>
            ))}
          </ul>
        )}
        {data?.has_more && <p className="mt-3 text-sm text-muted">Showing the newest {data.items.length} projects.</p>}
      </div>
    </PageContainer>
  )
}
