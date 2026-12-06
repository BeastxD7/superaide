// #406: one settings profile (strict, standard, relaxed) instead of dozens of switches.
import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '../../src/fixtures'

test('Settings offers three profiles, starts on Standard, saves a change and shows what is in force', async ({ page, owner }, info) => {
  void owner
  await page.goto('/dashboard/settings')
  const group = page.getByRole('radiogroup', { name: 'Settings profile' })
  await group.scrollIntoViewIfNeeded()
  await expect(group.getByRole('radio')).toHaveCount(3)
  await expect(group.getByRole('radio', { name: /Standard/ })).toBeChecked()
  await expect(group.getByText('For example:')).toHaveCount(3)

  await group.getByRole('radio', { name: /Strict/ }).click()
  await expect(page.getByText('Saved: Strict.')).toBeVisible()
  await page.reload()
  await expect(page.getByRole('radiogroup', { name: 'Settings profile' }).getByRole('radio', { name: /Strict/ })).toBeChecked()

  await page.getByTestId('profile-advanced').locator('summary').click()
  const row = page.getByRole('row', { name: /Second opinion/ })
  await expect(row).toContainText('on')
  await expect(row).toContainText('from your profile')
  const axe = await new AxeBuilder({ page }).include('#profile').analyze()
  expect(axe.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([])
  await page.locator('#profile').scrollIntoViewIfNeeded()
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/406-profile-${info.project.name}.png` })
})
