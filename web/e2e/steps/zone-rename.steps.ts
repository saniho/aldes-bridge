import { createBdd } from 'playwright-bdd'
import { expect } from '@playwright/test'
import './parameter-types'

const { Given, When, Then, After } = createBdd()

const MOCK_PRODUCT = {
  modem: 'MOCKMODEM',
  serial_number: 'MOCKMODEM_TONE',
  reference: 'TONE_AIR',
  name: 'T.ONE mock',
  type: 'TONE_AIR',
  isConnected: true,
  lastUpdatedDate: '2026-12-10T10:00:00Z',
  lastUpdatedAt: 1765360800,
  updatedAt: '2026-12-10T10:00:00Z',
  indicator: {
    qte_eau_chaude: 50,
    tmp_principal: 21.5,
    current_air_mode: 'B',
    current_water_mode: 'M',
    date_debut_vac: null,
    date_fin_vac: null,
    hors_gel: false,
    thermostats: [
      {
        ThermostatId: '0',
        thermostatId: '0',
        Name: 'Zone 1',
        CurrentTemperature: 21.5,
        CurrentHumidity: 45,
        TemperatureSet: 21
      }
    ],
    settings: { people: 0 }
  }
}

async function resetZoneNames(page: import('@playwright/test').Page) {
  for (let i = 0; i < 10; i++) {
    const res = await page.request.put(`/api/zones/${i}/name`, { data: { name: '' } })
    expect(res.ok()).toBeTruthy()
  }
}

After(async ({ page }) => {
  await resetZoneNames(page)
})

Given('les noms de zones sont réinitialisés', async ({ page }) => {
  await resetZoneNames(page)
})

Given('le snapshot simule une zone climatisée', async ({ page }) => {
  await page.route('**/aldesoc/v5/users/me/products', async (route) => {
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify([MOCK_PRODUCT])
    })
  })
})

When('je clique sur le crayon de la zone {texte}', async ({ page }, label: string) => {
  await page.getByRole('button', { name: `Renommer la zone ${label}` }).click()
})

When('je tape {texte} dans le nom de la zone', async ({ page }, name: string) => {
  await page.getByLabel('Nom de la zone').fill(name)
})

When('je valide le nom de la zone', async ({ page }) => {
  await page.getByLabel('Nom de la zone').press('Enter')
})

When('je clique sur la validation du nom', async ({ page }) => {
  await page.getByRole('button', { name: 'Valider le nom' }).click()
})

When('je presse {texte}', async ({ page }, key: string) => {
  await page.keyboard.press(key === 'Échap' ? 'Escape' : key)
})

Then(
  'le nom de la zone {texte} est {texte} côté API',
  async ({ page }, zone: string, name: string) => {
    const res = await page.request.get('/api/config')
    expect(res.ok()).toBeTruthy()
    const body = (await res.json()) as { zone_names: Record<string, string> }
    expect(body.zone_names[zone]).toBe(name)
  }
)

Then('le nom de la zone {texte} est vide côté API', async ({ page }, zone: string) => {
  const res = await page.request.get('/api/config')
  expect(res.ok()).toBeTruthy()
  const body = (await res.json()) as { zone_names: Record<string, string> }
  expect(body.zone_names[zone]).toBeUndefined()
})
