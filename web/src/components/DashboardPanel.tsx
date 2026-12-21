import { useEffect, useState } from 'react'
import { getProducts, sendCommand } from '../api'
import type { AldesProduct, Config, DeviceMode, DeviceProfile, HealthData } from '../types'
import { zoneLabel, type ZoneNames } from '../zoneNames'
import ZoneNameEditor from './ZoneNameEditor'
import styles from './DashboardPanel.module.css'

interface Props {
  config?: Config | null
  connected?: boolean
  health?: HealthData | null
  profile?: DeviceProfile | null
  zoneNames?: ZoneNames
  onZoneSaved?: (names: Record<string, string>) => void
}

/* ── helpers ── */

function deg(v: number | null | undefined): string {
  return v == null ? '—' : v.toFixed(1)
}

function pct(v: number | null | undefined): string {
  return v == null ? '—' : String(Math.round(v))
}

const FALLBACK_AIR_LABELS: Record<string, string> = {
  A: 'Arrêt', B: 'Confort', C: 'Éco', D: 'Auto A', E: 'Auto B',
  F: 'Froid confort', G: 'Froid boost', H: 'Froid A', I: 'Froid B',
}

const FALLBACK_WATER_LABELS: Record<string, string> = { L: 'Arrêt', M: 'Marche', N: 'Boost' }

function modeLabel(
  code: string | null | undefined,
  modes: DeviceMode[] | undefined,
  fallback: Record<string, string>,
): string {
  if (!code) return '—'
  return modes?.find((m) => m.code === code)?.label ?? fallback[code] ?? code
}

function airLabel(code: string | null | undefined, modes?: DeviceMode[]): string {
  return modeLabel(code, modes, FALLBACK_AIR_LABELS)
}

function waterLabel(code: string | null | undefined, modes?: DeviceMode[]): string {
  return modeLabel(code, modes, FALLBACK_WATER_LABELS)
}

function sensorValue(v: string | number | boolean | undefined): string {
  if (v == null || v === '') return '—'
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : v.toFixed(1)
  const s = String(v)
  if (s === 'null' || s === '--%%') return '—'
  return s
}

function compressorOn(mfac: number | null | undefined): boolean {
  return mfac != null && mfac !== 0
}

const PEOPLE_OPTIONS = [
  { idx: 0, label: '2 personnes' },
  { idx: 1, label: '3 personnes' },
  { idx: 2, label: '4 personnes' },
  { idx: 3, label: '5 personnes' },
  { idx: 4, label: '5+ personnes' },
]

function tempClass(v: number | null | undefined): string {
  if (v == null) return ''
  if (v < 5) return styles.cold
  if (v < 18) return styles.cool
  if (v < 24) return styles.warm
  return styles.hot
}

function fmtDur(since: number | null | undefined, now: number): string {
  if (!since) return '—'
  const s = Math.max(0, Math.floor(now / 1000 - since))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}min`
  return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}`
}

function fmtTime(ts: string | null | undefined): string {
  if (!ts) return '—'
  try {
    const d = new Date(ts)
    return d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' })
  } catch {
    return '—'
  }
}

/* ── component ── */

export default function DashboardPanel({ config, connected, health, profile, zoneNames, onZoneSaved }: Props) {
  const [products, setProducts] = useState<AldesProduct[]>([])
  const [now, setNow] = useState(() => Date.now())
  const [sysOpen, setSysOpen] = useState(false)
  const [sendingPeople, setSendingPeople] = useState(false)
  const [localPeopleIdx, setLocalPeopleIdx] = useState<number | null>(null)

  useEffect(() => {
    let alive = true
    const poll = () => { getProducts().then((p) => { if (alive) setProducts(p) }).catch(() => {}) }
    poll()
    const id = setInterval(poll, 5000)
    return () => { alive = false; clearInterval(id) }
  }, [])

  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 15_000)
    return () => clearInterval(id)
  }, [])

  const ind = products[0]?.indicator
  const zones = ind?.thermostats ?? []
  const extTemp = health?.text_ext
  const extHum = zones[0]?.CurrentHumidity
  const coOn = compressorOn(health?.mfac)

  const mfacVal = health?.mfac
  const hpcVal = health?.hpc

  const compressorOff = mfacVal == null || Number(mfacVal) === 0
  const hpc = !compressorOff && hpcVal != null && Number(hpcVal) !== 0
  const alertOn = hpc
  const ned = ind?.qte_eau_chaude

  const measuredTemps = zones
    .map((z) => z.CurrentTemperature)
    .filter((t): t is number => t != null)
  const avgTemp = measuredTemps.length > 0
    ? measuredTemps.reduce((s, t) => s + t, 0) / measuredTemps.length
    : null

  const apiPeopleIdx = ind?.settings?.people ?? 0
  const peopleIdx = localPeopleIdx ?? apiPeopleIdx
  const clientId = products[0]?.modem

  const airModes = [
    ...(profile?.air_modes_clim ?? []),
    ...(profile?.air_modes_heat ?? []),
    ...(profile?.air_modes ?? []),
  ]
  const waterModes = profile?.water_modes
  const showHotWater = profile?.ui?.show_hot_water !== false
  const showPeople = profile?.ui?.show_people !== false
  const showSensors = profile?.ui?.show_sensors === true
  const sensorMeta = showSensors
    ? (profile?.ha_discovery?.entities?.sensors ?? []).filter(
        (s) => s.entity_category !== 'diagnostic',
      )
    : []
  const sensorValues = ind?.sensors ?? {}
  const hasOutdoor = extTemp != null || extHum != null

  useEffect(() => {
    if (localPeopleIdx !== null && localPeopleIdx === apiPeopleIdx) {
      setLocalPeopleIdx(null)
    }
  }, [apiPeopleIdx])

  async function changePeople(newIdx: number) {
    if (sendingPeople || newIdx === peopleIdx) return
    if (!clientId) return
    setSendingPeople(true)
    try {
      const payload = JSON.stringify({ id: 1, jsonrpc: '2.0', method: 'changePeople', params: [String(newIdx)] })
      await sendCommand(`devices/${clientId}/messages/devicebound`, payload, 1)
      setLocalPeopleIdx(newIdx)
    } catch {
      /* ignore */
    } finally {
      setSendingPeople(false)
    }
  }

  const consignes = config?.consignes ?? {}
  const pendingConsignes = Object.entries(consignes).filter(([, c]) => !c.confirmed)

  return (
    <div className={styles.dash}>
      {/* ── 1. Header ── */}
      <header className={styles.header}>
        <h1 className={styles.title}>Aldes Bridge</h1>
        <span className={connected ? styles.badgeOk : styles.badgeOff}>
          <span className={connected ? styles.dotGreen : styles.dotRed} />
          {connected ? 'Connectée' : 'Hors ligne'}
        </span>
      </header>

      {/* ── 2. Alertes ── */}
      {alertOn && (
        <div className={styles.alert}>
          <span className={styles.alertIcon}>!</span>
          <span className={styles.alertText}>
            {hpc && 'Pression circuit haute'}
          </span>
        </div>
      )}

      {/* ── 3. Actions rapides ── */}
      <div className={styles.actions}>
        <div className={styles.btnAction + ' ' + styles.btnStatus}>
          <span className={styles.btnIcon}>⏻</span>
          <span className={styles.btnLabel}>Arrêt</span>
          <span className={styles.btnState}>{!connected ? 'Hors ligne' : 'Prêt'}</span>
        </div>
        {health?.mfac != null && (
          <div className={styles.btnAction + ' ' + (coOn ? styles.btnActive : '')}>
            <span className={styles.btnIcon}>⚙</span>
            <span className={styles.btnLabel}>Compresseur</span>
            <span className={styles.btnState}>{coOn ? 'Marche' : 'Arrêt'}</span>
          </div>
        )}
      </div>

      {/* ── 4. Extérieur ── */}
      {hasOutdoor && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Extérieur</div>
          <div className={styles.twoCol}>
            <div className={styles.statCard}>
              <span className={styles.statLabel}>Température</span>
              <span className={styles.statValue + ' ' + tempClass(extTemp)}>
                {deg(extTemp)}<span className={styles.unit}>°C</span>
              </span>
            </div>
            <div className={styles.statCard}>
              <span className={styles.statLabel}>Humidité</span>
              <span className={styles.statValue}>
                {pct(extHum)}<span className={styles.unit}>%</span>
              </span>
            </div>
          </div>
        </div>
      )}

      {/* ── 5. Zones ── */}
      {zones.length > 0 && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Zones climatisées</div>
          <div className={styles.zoneGrid}>
            {zones.map((z, i) => {
              const zoneId = String(z.ThermostatId || i)
              const customName = zoneNames?.[zoneId] ?? ''
              return (
                <div key={zoneId} className={styles.zoneCell}>
                  <div className={styles.zoneHead}>
                    <span className={styles.zoneName}>{zoneLabel(zoneId, zoneNames)}</span>
                    <ZoneNameEditor
                      zone={zoneId}
                      name={customName}
                      placeholder={zoneLabel(zoneId, null)}
                      onSaved={onZoneSaved}
                    />
                  </div>
                  <span className={styles.zoneTemp + ' ' + tempClass(z.CurrentTemperature)}>
                    {deg(z.CurrentTemperature)}°
                  </span>
                </div>
              )
            })}
            {zones.length > 1 && avgTemp != null && (
              <div className={styles.zoneCell + ' ' + styles.zoneAvg}>
                <span className={styles.zoneName}>Moyenne</span>
                <span className={styles.zoneTemp}>{deg(avgTemp)}°</span>
              </div>
            )}
          </div>
        </div>
      )}

      {/* ── 6. Capteurs ── */}
      {sensorMeta.length > 0 && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Capteurs</div>
          <div className={styles.sensorGrid}>
            {sensorMeta.map((s) => (
              <div key={s.key} className={styles.sensorCell}>
                <span className={styles.sensorName}>{s.name || s.key}</span>
                <span className={styles.sensorValue}>
                  {sensorValue(sensorValues[s.key])}
                  {s.unit && <span className={styles.unit}>{s.unit}</span>}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── 7. Eau chaude ── */}
      {showHotWater && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Eau chaude</div>
          <div className={styles.ecsBar}>
            <div className={styles.progressTrack}>
              <div
                className={styles.progressFill + (ned != null && ned < 20 ? ' ' + styles.progressLow : '')}
                style={{ width: `${ned ?? 0}%` }}
              />
            </div>
            <span className={styles.ecsPct}>{pct(ned)}%</span>
          </div>
          <div className={styles.ecsMeta}>
            <span className={styles.ecsMode}>Mode : {waterLabel(ind?.current_water_mode, waterModes)}</span>
            <span className={styles.ecsMode}>Ventilation : {airLabel(ind?.current_air_mode, airModes)}</span>
          </div>
        </div>
      )}

      {/* ── 8. Présence ── */}
      {showPeople && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Présence</div>
          <div className={styles.presence}>
            <span className={styles.presenceLabel}>Nombre de personnes</span>
            <select
              className={styles.presenceSelect}
              value={peopleIdx}
              disabled={sendingPeople}
              onChange={(e) => changePeople(Number(e.target.value))}
            >
              {PEOPLE_OPTIONS.map((o) => (
                <option key={o.idx} value={o.idx}>{o.label}</option>
              ))}
            </select>
          </div>
        </div>
      )}

      {/* ── 9. Consignes actives ── */}
      {pendingConsignes.length > 0 && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>Consignes en attente</div>
          <div className={styles.consigneList}>
            {pendingConsignes.map(([zone, c]) => (
              <div key={zone} className={styles.consigneRow}>
                <span className={styles.consigneZone}>{zoneLabel(zone, zoneNames)}</span>
                <span className={styles.consigneVal}>{c.requested.toFixed(1)}°C</span>
                <span className={styles.consigneStatus}>
                  {c.confirmed
                    ? 'Confirmée'
                    : (c.resends ?? 0) > 0
                      ? `En attente (renvoi ${c.resends}/2)`
                      : `En attente${c.attempts && c.attempts > 0 ? ` (essai ${c.attempts})` : ''}`}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* ── 10. Dernière mise à jour ── */}
      <div className={styles.lastUpdate}>
        Dernière mise à jour : {fmtTime(products[0]?.updatedAt) || fmtTime(products[0]?.lastUpdatedDate)}
      </div>

      {/* ── 11. Infos système ── */}
      <div className={styles.sysSection}>
        <button className={styles.sysToggle} type="button" onClick={() => setSysOpen(!sysOpen)}>
          <span>Infos système</span>
          <span className={styles.sysArrow + (sysOpen ? ' ' + styles.sysArrowOpen : '')}>▸</span>
        </button>
        {sysOpen && (
          <div className={styles.sysGrid}>
            <div className={styles.sysRow}>
              <span className={styles.sysLabel}>Box</span>
              <span className={styles.sysVal}>{fmtDur(config?.box_since, now)}</span>
            </div>
            <div className={styles.sysRow}>
              <span className={styles.sysLabel}>Azure</span>
              <span className={styles.sysVal}>{fmtDur(config?.cloud_since, now)}</span>
            </div>
            <div className={styles.sysRow}>
              <span className={styles.sysLabel}>Mode</span>
              <span className={styles.sysVal}>{config?.mode ?? '—'}</span>
            </div>
            <div className={styles.sysRow}>
              <span className={styles.sysLabel}>Version</span>
              <span className={styles.sysVal}>{config?.server_version ?? '—'}</span>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
