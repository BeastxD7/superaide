// #735: the whole path to an approved PRD through the screens: the interview, "That's all", the drafted PRD, one open
// question, finalize and sign. Needs a model, so it runs against the fake Anthropic (E2E_BRAIN=1, nightly and local):
//   E2E_BRAIN=1 E2E_SLOT=41 npx playwright test tests/factory/factory-prd.brain.spec.ts --project=desktop
import { expect, test } from '../../src/fixtures'
import { startProject } from '../../src/helpers/factory'

test.skip(process.env.E2E_BRAIN !== '1', 'needs E2E_BRAIN=1 (a fake Anthropic)')
test.use({ ownerState: 'hired' }) // the hosted stack puts a "brain" step first; the test answers it itself

const shot = (name: string) => (process.env.SHOT_DIR ? `${process.env.SHOT_DIR}/${process.env.SHOT_PREFIX ?? 'after'}-${name}.png` : `test-results/${name}.png`)

test.describe('software factory with a model', () => {
  test('the interview to an approved PRD, end to end with the fake model', async ({ page, api, owner }) => {
    test.setTimeout(120_000)
    void owner
    await api.ok(api.get('/app/onboarding'))
    await api.answer('brain', { choice: 'credits' })
    await api.completeIntroduction()
    await startProject(page)
    const lines = [
      'Dispatchers and drivers will use it',
      'A dispatcher creates a job and assigns a driver',
      'Jobs and drivers, kept in a spreadsheet today',
      'It must send e-mail through our mail account',
      'Use our green logo and a friendly tone',
      'About forty people, on phones, easy to read',
      'It has to run on our own server',
      'Dispatchers stop using the spreadsheet',
    ]
    const finish = page.getByRole('button', { name: /That.s all/ })
    for (const [i, line] of lines.entries()) {
      await expect(finish).toBeDisabled()
      await page.getByLabel('Your answer').fill(line)
      await page.getByRole('button', { name: 'Send', exact: true }).click()
      await expect(page.getByTestId('checklist-count')).toHaveText(`${i + 1} of 8`)
    }
    await expect(finish).toBeEnabled()
    await page.screenshot({ path: shot('factory-interview-done-1280'), fullPage: true })
    await finish.click()
    await expect(page.getByText('The interview is finished.')).toBeVisible()

    await page.getByRole('button', { name: 'Draft the PRD' }).click()
    await expect(page.getByRole('heading', { level: 4, name: /R-001 Assign a delivery job/ })).toBeVisible()
    const approve = page.getByRole('button', { name: 'Approve this PRD' })
    await expect(approve).toBeDisabled()
    await expect(page.getByRole('button', { name: 'Finalize the PRD' })).toBeDisabled()
    await page.getByLabel('Answer to Q-001').fill('The company mail account')
    await page.getByRole('button', { name: 'Answer Q-001' }).click()
    await page.getByRole('button', { name: 'Finalize the PRD' }).click()
    await approve.click()
    await expect(page.getByTestId('approval-record')).toContainText('PRD approved')
    await page.screenshot({ path: shot('factory-e2e-approved-1280'), fullPage: true })
  })
})
