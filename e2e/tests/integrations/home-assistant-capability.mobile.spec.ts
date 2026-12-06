// #670: the Home Assistant pages fit a 390px phone.
import { expect, test } from '../../src/fixtures'
import { expectNoHorizontalScroll } from '../../src/helpers/accounts'

test.use({ viewport: { width: 390, height: 844 } })

test('the Home Assistant pages fit 390px', async ({ page, api, owner }, info) => {
  void owner
  const cards = await api.ok<{ id: string; permissions: { id: string }[] }[]>(api.get('/app/skills'))
  const ha = cards.find((c) => c.id === 'superaide/home-assistant')!
  await api.ok(api.post('/app/skills/superaide/home-assistant/install', { accepted: ha.permissions.map((p) => p.id) }))
  const marks: Record<string, string> = {
    '': 'Every device action waits for your yes',
    '/devices': "Home Assistant isn't connected yet",
    '/limits': 'Home lookups per hour',
  }
  for (const [path, text] of Object.entries(marks)) {
    await page.goto(`/dashboard/capabilities/homeassistant${path}`)
    await expect(page.getByText(text).first()).toBeVisible()
    await expectNoHorizontalScroll(page)
  }
  if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/670-home-${info.project.name}.png` })
})
