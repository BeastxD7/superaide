// #735: the factory screens on a 390px phone: nothing runs off the side, the buttons can be reached and say why they are off.
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '../../src/fixtures'
import { expectNoSidewaysScroll } from '../../src/helpers/workspace'
import { seedPrd, startProject } from '../../src/helpers/factory'

const shot = (name: string) => (process.env.SHOT_DIR ? `${process.env.SHOT_DIR}/${process.env.SHOT_PREFIX ?? 'after'}-${name}.png` : `test-results/${name}.png`)

test('the factory pages fit a 390px phone', async ({ page, owner }) => {
  void owner
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/dashboard/factory')
  await expect(page.getByRole('heading', { level: 1, name: 'Software factory' })).toBeVisible()
  await expectNoSidewaysScroll(page)
  await page.screenshot({ path: shot('factory-list-empty-390') })

  const id = await startProject(page)
  await expect(page.getByRole('button', { name: /That.s all/ })).toBeDisabled()
  await expect(page.getByText(/Still open: Users/)).toBeVisible()
  await expectNoSidewaysScroll(page)
  await page.screenshot({ path: shot('factory-interview-390'), fullPage: true })

  await seedPrd(id)
  await page.reload()
  await expect(page.getByText('NEEDS CLARIFICATION')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve this PRD' })).toBeDisabled()
  await expectNoSidewaysScroll(page)
  await page.getByLabel('Answer to Q-001').fill('The company mail account')
  await page.getByRole('button', { name: 'Answer Q-001' }).click()
  await page.getByRole('button', { name: 'Finalize the PRD' }).click()
  await page.getByRole('button', { name: 'Approve this PRD' }).click()
  await expect(page.getByTestId('approval-record')).toBeVisible()
  await expectNoSidewaysScroll(page)
  await page.screenshot({ path: shot('factory-prd-approved-390'), fullPage: true })
  const axe = await new AxeBuilder({ page }).include('[data-page-container]').analyze()
  expect(axe.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([])
})
