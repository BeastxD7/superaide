// Helpers for the software factory specs (#735).
import { createHash, randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { expect, query, type Api } from '../fixtures'

export const PROJECT_NAME = 'Delivery dispatch board'

type Scope = { tenant_id: string; agent_id: string }

/** Start a project through the page; resolves to its id once the interview is open. */
export async function startProject(page: Page, name = PROJECT_NAME): Promise<string> {
  await page.goto('/dashboard/factory')
  await page.getByLabel('Project name').fill(name)
  await page.getByRole('button', { name: 'Start a project' }).click()
  await expect(page).toHaveURL(/\/dashboard\/factory\/[0-9a-f-]{36}$/)
  await expect(page.getByRole('heading', { level: 1, name })).toBeVisible()
  return page.url().split('/').pop() as string
}

/** A drafted PRD with two requirements and one open question, stored as the analyst would have stored it. */
export async function seedPrd(projectId: string, opts: { question?: boolean } = {}): Promise<void> {
  const [scope] = await query<Scope>('SELECT tenant_id, agent_id FROM factory_project WHERE id = $1', [projectId])
  const scenario = { title: 'Assign', given: ['a new job'], when: ['the dispatcher picks a driver'], then: ['the driver sees the job'] }
  const doc = {
    requirements: [
      { id: 'R-001', title: 'Assign a delivery job', description: 'A dispatcher creates a job and picks a driver.', status: 'active', retired_reason: '', scenarios: [scenario] },
      { id: 'R-002', title: 'Mark a job done', description: 'The driver marks a job as delivered.', status: 'active', retired_reason: '', scenarios: [scenario] },
    ],
    assumptions: [{ id: 'A-001', text: 'People use it on their phones.' }],
    decisions: [],
    questions: opts.question === false ? [] : [{ id: 'Q-001', text: 'Which mail account should notifications come from?', status: 'open', answer: '' }],
    finalized: false,
  }
  const content = JSON.stringify(doc, null, 2)
  const artifactId = randomUUID()
  await query(`INSERT INTO factory_artifact (id, tenant_id, agent_id, project_id, kind, name) VALUES ($1, $2, $3, $4, 'requirements', 'PRD')`, [
    artifactId, scope.tenant_id, scope.agent_id, projectId,
  ])
  await query(
    `INSERT INTO factory_artifact_version (id, tenant_id, agent_id, project_id, artifact_id, version, content, content_hash, parent_hash, author)
     VALUES ($1, $2, $3, $4, $5, 1, $6, $7, '', 'analyst')`,
    [randomUUID(), scope.tenant_id, scope.agent_id, projectId, artifactId, content, createHash('sha256').update(content).digest('hex')],
  )
}

/** The owner's projects as the API lists them. */
export async function projectsOf(api: Api): Promise<{ project_id: string; name: string; stage: string }[]> {
  return (await api.ok<{ items: { project_id: string; name: string; stage: string }[] }>(api.get('/app/factory/projects'))).items
}
