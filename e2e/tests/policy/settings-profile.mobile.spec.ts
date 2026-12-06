// #406 at 390px: the three profiles stack, are easy to tap and nothing scrolls sideways.
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '../../src/fixtures'
import { expectNoHorizontalScroll } from '../../src/helpers/accounts'

test.use({ viewport: { width: 390, height: 844 } })

test('the settings profile selector fits 390px', async ({ page, owner }, info) => {
  void owner
  await page.goto('/dashboard/settings')
  const group = page.getByRole('radiogroup', { name: 'Settings profile' })
  await group.scrollIntoViewIfNeeded()
  await expect(group.getByRole('radio')).toHaveCount(3)
  await group.getByRole('radio', { name: /Relaxed/ }).click()
  await expect(page.getByText('Saved: Relaxed.')).toBeVisible()
  await expectNoHorizontalScroll(page)
  const axe = await new AxeBuilder({ page }).include('#profile').analyze()
  expect(axe.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([])
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/406-profile-${info.project.name}.png` })
})
