// ADR 0016: Discord on Connections. The row says what to add (the Developer Portal steps), a saved token shows as
// connected with a hint and never in full, and a refused token shows the service's sentence without echoing the token.
// The service answer is planted with page.route: no real Discord.
import type { Page, Route } from '@playwright/test'
import { expect, test } from '../../src/fixtures'
import { plantSecret } from '../../src/helpers/vault'
import { expectNoHorizontalScroll } from '../../src/helpers/accounts'

const TOKEN = ['MTIzNDU2Nzg5MDEyMzQ1Njc4', 'GxYzAb', 'k'.repeat(27)].join('.')

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })

async function open(page: Page) {
  await page.goto('/dashboard/connections')
  await page.getByRole('button', { name: /^Discord/ }).click()
}
const shot = async (page: Page, name: string, info: { project: { name: string } }) => {
  await page.waitForTimeout(500) // the row's open animation
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/${process.env.SHOT_PREFIX ?? 'after'}-${name}-${info.project.name}.png` })
}

test.describe('Discord', () => {
  test('the row says what to add, step by step, and links to the Developer Portal', async ({ page, owner }, info) => {
    void owner
    await open(page)
    await expect(page.getByText('Reset Token', { exact: false })).toBeVisible()
    await expect(page.getByRole('link', { name: 'Open the Discord Developer Portal' })).toHaveAttribute('href', /discord\.com\/developers\/applications/)
    await expect(page.getByLabel('Bot token from the Discord Developer Portal')).toBeVisible()
    await expectNoHorizontalScroll(page)
    await shot(page, 'discord-steps', info)
  })

  test('a token Discord refuses shows its sentence and the token is not echoed', async ({ page, owner }) => {
    void owner
    await page.route('**/api/app/connections/discord', (route) =>
      route.request().method() === 'POST'
        ? json(route, { detail: "Discord didn't accept that token. Reset it on the Bot page of your application and copy it again." }, 400)
        : route.continue(),
    )
    await open(page)
    await page.getByLabel('Bot token from the Discord Developer Portal').fill(TOKEN)
    await page.getByRole('button', { name: 'Check and save' }).click()
    await expect(page.getByText("Discord didn't accept that token", { exact: false })).toBeVisible()
    await expect(page.locator('body')).not.toContainText(TOKEN)
  })

  test('a saved token shows as connected with a hint, never in full', async ({ page, owner }, info) => {
    void owner
    await plantSecret('discord', 'bot_token', TOKEN)
    await page.goto('/dashboard/connections')
    const row = page.getByRole('button', { name: /^Discord/ })
    await expect(row).toContainText('Connected')
    await expect(page.locator('body')).not.toContainText(TOKEN)
    await shot(page, 'discord-connected', info)
  })
})
