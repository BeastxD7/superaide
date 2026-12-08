// #735: the software factory's owner screens (phase 1: interview, PRD, sign-off), desktop. Most flows run on the offline
// stack (the PRD is stored the way the analyst would have, so no model is needed); the full interview to an approved PRD
// needs a model and runs with E2E_BRAIN=1 against the fake Anthropic:
//   E2E_BRAIN=1 E2E_SLOT=41 npx playwright test tests/factory/factory-prd.brain.spec.ts --project=desktop
import AxeBuilder from '@axe-core/playwright'
import { BASE_URL } from '../../src/env'
import { Api, expect, newPerson, test } from '../../src/fixtures'
import { PROJECT_NAME, projectsOf, seedPrd, startProject } from '../../src/helpers/factory'

const shot = (name: string) => (process.env.SHOT_DIR ? `${process.env.SHOT_DIR}/${process.env.SHOT_PREFIX ?? 'after'}-${name}.png` : `test-results/${name}.png`)

test.describe('software factory', () => {
  test('a new project opens the interview with every topic open and cannot be finished early', async ({ page, api, owner }) => {
    void owner
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.goto('/dashboard/factory')
    await expect(page.getByRole('heading', { level: 1, name: 'Software factory' })).toBeVisible()
    await expect(page.getByText('No projects yet')).toBeVisible()
    await page.screenshot({ path: shot('factory-list-empty-1280') })

    const id = await startProject(page)
    await expect(page.getByTestId('checklist-count')).toHaveText('0 of 8')
    await expect(page.getByRole('progressbar', { name: 'Topics covered' })).toHaveAttribute('aria-valuenow', '0')
    await expect(page.getByRole('list', { name: 'Interview topics' }).getByRole('listitem')).toHaveCount(8)
    const finish = page.getByRole('button', { name: /That.s all/ })
    await expect(finish).toBeDisabled()
    await expect(page.getByText(/Still open: Users, Main flows/)).toBeVisible()
    await expect(page.getByRole('log', { name: 'Interview conversation' })).toContainText('business analyst')
    // early finish is refused by the server as well as by the button
    expect((await api.post(`/app/factory/projects/${id}/intake/confirm`)).status()).toBe(409)
    // the PRD part says what comes first
    await expect(page.getByText(/Finish the interview first/)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Approve this PRD' })).toBeDisabled()
    await page.screenshot({ path: shot('factory-interview-1280'), fullPage: true })
    const axe = await new AxeBuilder({ page }).include('[data-page-container]').analyze()
    expect(axe.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([])

    await page.goto('/dashboard/factory')
    await expect(page.getByRole('link', { name: new RegExp(PROJECT_NAME) })).toContainText('Interview')
  })

  test('without a model the interview pauses and keeps what was typed out of the record', async ({ page, owner }) => {
        void owner
    await startProject(page)
    await page.getByLabel('Your answer').fill('Our dispatchers and drivers will use it')
    await page.getByRole('button', { name: 'Send', exact: true }).click()
    await expect(page.getByText(/The analyst is paused right now\. No AI model is connected/)).toBeVisible()
    await expect(page.getByTestId('checklist-count')).toHaveText('0 of 8')
  })

  test('approval is refused while a question is open; once answered the PRD is finalized and signed with who, when and a hash; an edit makes it stale', async ({
    page,
    owner,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 })
    const id = await startProject(page)
    await seedPrd(id)
    await page.reload()

    await expect(page.getByRole('heading', { level: 4, name: /R-001 Assign a delivery job/ })).toBeVisible()
    await expect(page.getByText('NEEDS CLARIFICATION')).toBeVisible()
    const finalize = page.getByRole('button', { name: 'Finalize the PRD' })
    const approve = page.getByRole('button', { name: 'Approve this PRD' })
    await expect(finalize).toBeDisabled()
    await expect(page.getByText('1 question(s) still need your answer.')).toBeVisible()
    await expect(approve).toBeDisabled()
    await expect(page.getByText(/Finalize the PRD first/)).toBeVisible()
    await page.screenshot({ path: shot('factory-prd-blocked-1280'), fullPage: true })

    // an empty answer does not count
    await expect(page.getByRole('button', { name: 'Answer Q-001' })).toBeDisabled()
    await page.getByLabel('Answer to Q-001').fill('The company mail account')
    await page.getByRole('button', { name: 'Answer Q-001' }).click()
    await expect(page.getByText('Your answer: The company mail account')).toBeVisible()
    await expect(finalize).toBeEnabled()
    await expect(approve).toBeDisabled()

    await finalize.click()
    await expect(approve).toBeEnabled()
    await expect(page.getByText(/You are signing version \d+ \([0-9a-f]{8}\)/)).toBeVisible()
    await page.screenshot({ path: shot('factory-prd-ready-1280'), fullPage: true })
    await approve.click()

    const record = page.getByTestId('approval-record')
    await expect(record).toContainText('PRD approved')
    await expect(record).toContainText(`${owner.name} (you)`)
    await expect(record.locator('code')).toHaveText(/^[0-9a-f]{8}$/)
    await expect(page.getByTestId('stale-banner')).toHaveCount(0)
    await page.screenshot({ path: shot('factory-prd-approved-1280'), fullPage: true })
    const axe = await new AxeBuilder({ page }).include('[data-page-container]').analyze()
    expect(axe.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([])

    // it survives a reload, and the list says so
    await page.reload()
    await expect(page.getByTestId('approval-record')).toBeVisible()

    // editing the PRD after the signature: the signature stops counting
    await page.getByRole('button', { name: 'Remove R-002 from the project' }).click()
    const stale = page.getByTestId('stale-banner')
    await expect(stale).toContainText('no longer counts')
    await expect(page.getByTestId('approval-record')).toHaveCount(0)
    await expect(approve).toBeDisabled()
    await expect(page.getByText(/The PRD changed after you signed it/)).toBeVisible()
    await page.screenshot({ path: shot('factory-prd-stale-1280'), fullPage: true })
    await finalize.click()
    await expect(approve).toBeEnabled()
    await approve.click()
    await expect(page.getByTestId('approval-record')).toBeVisible()
    await expect(page.getByTestId('stale-banner')).toHaveCount(0)

    await page.goto('/dashboard/factory')
    await expect(page.getByRole('link', { name: new RegExp(PROJECT_NAME) })).toContainText('PRD approved')
  })

  test('another owner cannot see or touch the project', async ({ page, api, owner, browser }) => {
    void owner
    const id = await startProject(page)
    await seedPrd(id, { question: false })
    const context = await browser.newContext({ baseURL: BASE_URL })
    const other = new Api(context.request)
    await other.signup(newPerson('Priya Tan'))
    await other.hire()
    await other.completeIntroduction()
    expect(await projectsOf(other)).toEqual([])
    expect((await projectsOf(api)).map((p) => p.project_id)).toEqual([id])
    for (const path of [`/app/factory/projects/${id}/prd`, `/app/factory/projects/${id}/intake`, `/app/factory/projects/${id}/baseline`]) {
      expect((await other.get(path)).status(), path).toBe(404)
    }
    for (const path of [`/app/factory/projects/${id}/prd/finalize`, `/app/factory/projects/${id}/prd/draft`, `/app/factory/projects/${id}/intake/confirm`]) {
      expect((await other.post(path)).status(), path).toBe(404)
    }
    const otherPage = await context.newPage()
    await otherPage.goto(`/dashboard/factory/${id}`)
    await expect(otherPage.getByText(/Couldn't load this project/)).toBeVisible()
    await expect(otherPage.getByText('Assign a delivery job')).toHaveCount(0)
    await context.close()
  })

  test('a signed-out visitor is sent to log in', async ({ page, api }) => {
    void api
    await page.goto('/dashboard/factory')
    await expect(page).toHaveURL(/\/login/)
  })
})
