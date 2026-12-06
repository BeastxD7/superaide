// #670: Home Assistant is a capability with its own page: the connection (the owner's own install, checked by the SSRF
// guard, token in the vault), the devices and actions Ava may use (empty until chosen) and the limits.
import AxeBuilder from '@axe-core/playwright'
import { createServer, type Server } from 'node:http'
import type { AddressInfo } from 'node:net'
import { expect, test } from '../../src/fixtures'

const TOKEN = 'eyJ.fake-long-lived-token-for-e2e-only.abc123'
const STATES = [
  { entity_id: 'light.porch', state: 'off', attributes: { friendly_name: 'Porch light' } },
  { entity_id: 'sensor.garage_temp', state: '12', attributes: { friendly_name: 'Garage temperature' } },
  { entity_id: 'lock.front_door', state: 'locked', attributes: { friendly_name: 'Front door' } },
]

// A fake Home Assistant on this machine: the backend of a self-hosted install may reach a private address.
function fakeHomeAssistant(): Promise<{ server: Server; url: string }> {
  return new Promise((resolve) => {
    const server = createServer((req, res) => {
      res.setHeader('content-type', 'application/json')
      if (req.headers.authorization !== `Bearer ${TOKEN}`) return void res.writeHead(401).end('{}')
      if (req.url === '/api/') return void res.end(JSON.stringify({ message: 'API running.' }))
      if (req.url === '/api/states') return void res.end(JSON.stringify(STATES))
      res.writeHead(404).end('{}')
    })
    server.listen(0, '127.0.0.1', () => resolve({ server, url: `http://127.0.0.1:${(server.address() as AddressInfo).port}` }))
  })
}

test('the Home Assistant page connects, hides the token, and keeps devices empty until the owner chooses', async ({ page, api, owner }, info) => {
  test.setTimeout(150_000) // a real connect, two saves and a reload
  void owner
  const { server, url } = await fakeHomeAssistant()
  try {
    const cards = await api.ok<{ id: string; permissions: { id: string }[] }[]>(api.get('/app/skills'))
    const ha = cards.find((c) => c.id === 'superaide/home-assistant')!
    await api.ok(api.post('/app/skills/superaide/home-assistant/install', { accepted: ha.permissions.map((p) => p.id) }))

    await page.goto('/dashboard/capabilities/homeassistant')
    await expect(page.getByRole('heading', { name: 'Home Assistant' }).first()).toBeVisible()
    await expect(page.getByText('Every device action waits for your yes')).toBeVisible() // the fixed rules, read-only

    const connection = page.getByRole('group', { name: 'Home Assistant connection' })
    await connection.getByLabel('Home Assistant address').fill(url)
    await connection.getByLabel('Long-lived access token').fill('x'.repeat(30))
    await connection.getByRole('button', { name: 'Connect Home Assistant' }).click()
    await expect(connection.getByText("Home Assistant didn't accept the access token")).toBeVisible() // wrong token connects nothing

    await connection.getByLabel('Long-lived access token').fill(TOKEN)
    await connection.getByRole('button', { name: 'Connect Home Assistant' }).click()
    await expect(connection.getByText(/Connected to 127\.0\.0\.1:/)).toBeVisible()
    await expect(page.getByText(TOKEN)).toHaveCount(0) // never shown again

    await page.goto('/dashboard/capabilities/homeassistant/devices')
    const group = page.getByRole('group', { name: 'Devices and actions' })
    await expect(group.getByLabel(/Porch light/)).not.toBeChecked() // nothing is allowed until the owner ticks it
    await expect(group.getByText('Front door')).toHaveCount(0) // a lock is never offered
    await group.getByLabel(/Porch light/).check()
    await group.getByLabel('Turn a light on').check()
    await group.getByRole('button', { name: 'Save devices and actions' }).click()
    await expect(group.getByText('Devices and actions saved.')).toBeVisible()
    await page.reload()
    await expect(page.getByRole('group', { name: 'Devices and actions' }).getByLabel(/Porch light/)).toBeChecked()

    await page.goto('/dashboard/capabilities/homeassistant/limits')
    const limits = page.getByRole('group', { name: 'How Ava uses your Home Assistant' })
    await expect(limits.getByLabel('Device requests per hour')).toHaveValue('10')
    await limits.getByLabel('Device requests per hour').selectOption('3')
    await expect(limits.getByText('Device requests per hour saved.')).toBeVisible()

    const axe = await new AxeBuilder({ page }).analyze()
    expect(axe.violations.filter((v) => v.impact === 'critical' || v.impact === 'serious').map((v) => `${v.id}: ${v.help}`)).toEqual([])
    if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/670-home-${info.project.name}.png` })
  } finally {
    server.close()
  }
})

test('an address the SSRF guard refuses is never saved', async ({ page, api, owner }) => {
  void owner
  const cards = await api.ok<{ id: string; permissions: { id: string }[] }[]>(api.get('/app/skills'))
  const ha = cards.find((c) => c.id === 'superaide/home-assistant')!
  await api.ok(api.post('/app/skills/superaide/home-assistant/install', { accepted: ha.permissions.map((p) => p.id) }))
  await page.goto('/dashboard/capabilities/homeassistant')
  const connection = page.getByRole('group', { name: 'Home Assistant connection' })
  await connection.getByLabel('Home Assistant address').fill('http://169.254.169.254')
  await connection.getByLabel('Long-lived access token').fill(TOKEN)
  await connection.getByRole('button', { name: 'Connect Home Assistant' }).click()
  await expect(connection.getByText("That address isn't allowed.")).toBeVisible()
  await page.goto('/dashboard/capabilities/homeassistant/devices')
  await expect(page.getByText("Home Assistant isn't connected yet, so there is nothing to choose here.")).toBeVisible()
})
