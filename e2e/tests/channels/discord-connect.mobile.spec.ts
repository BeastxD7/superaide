// ADR 0016 on a phone: the Discord steps and token field fit the screen.
import { expect, test } from '../../src/fixtures'
import { expectNoHorizontalScroll } from '../../src/helpers/accounts'

test('the Discord guide and token field fit the phone', async ({ page, owner }) => {
  void owner
  await page.goto('/dashboard/connections')
  await page.getByRole('button', { name: /^Discord/ }).click()
  await expect(page.getByText('Reset Token', { exact: false })).toBeVisible()
  await expect(page.getByLabel('Bot token from the Discord Developer Portal')).toBeVisible()
  await expectNoHorizontalScroll(page)
  await page.waitForTimeout(500) // the row's open animation
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/${process.env.SHOT_PREFIX ?? 'after'}-discord-steps-mobile.png` })
})
