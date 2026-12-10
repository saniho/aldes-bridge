export type ZoneNames = Record<string, string> | null | undefined

/**
 * Libellé d'une zone : nom personnalisé s'il existe, sinon « Zone N ».
 *
 * Le repli est calculé depuis l'identifiant de thermostat (stable entre deux
 * appels) et non depuis la position dans la liste, qui peut varier quand une
 * zone devient inactive.
 */
export function zoneLabel(zoneId: string | number | null | undefined, names?: ZoneNames): string {
  if (zoneId === null || zoneId === undefined) return 'Zone'
  const key = String(zoneId)
  const custom = names?.[key]?.trim()
  if (custom) return custom
  const index = Number(key)
  return Number.isFinite(index) ? `Zone ${index + 1}` : `Zone ${key}`
}
