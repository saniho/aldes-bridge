import { useEffect, useRef, useState } from 'react'
import { setZoneName } from '../api'
import styles from './ZoneNameEditor.module.css'

const MAX_NAME_LEN = 40

interface Props {
  zone: string
  name?: string
  placeholder?: string
  onSaved?: (names: Record<string, string>) => void
}

function PencilIcon() {
  return (
    <svg viewBox="0 0 24 24" width="12" height="12" aria-hidden="true" focusable="false">
      <path
        fill="currentColor"
        d="M3 17.25V21h3.75L17.81 9.94l-3.75-3.75L3 17.25zM20.71 7.04a1 1 0 0 0 0-1.41l-2.34-2.34a1 1 0 0 0-1.41 0l-1.83 1.83 3.75 3.75 1.83-1.83z"
      />
    </svg>
  )
}

export default function ZoneNameEditor({ zone, name = '', placeholder, onSaved }: Props) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(name)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (editing) inputRef.current?.select()
  }, [editing])

  const start = () => {
    setDraft(name)
    setError(null)
    setEditing(true)
  }

  const cancel = () => {
    if (saving) return
    setDraft(name)
    setEditing(false)
  }

  const save = async () => {
    if (saving) return
    const value = draft.trim().slice(0, MAX_NAME_LEN)
    setSaving(true)
    setError(null)
    try {
      const names = await setZoneName(zone, value)
      onSaved?.(names)
      setEditing(false)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  if (!editing) {
    return (
      <button
        type="button"
        className={styles.pencil}
        title="Renommer la zone"
        aria-label={`Renommer la zone ${placeholder || zone}`}
        onClick={start}
      >
        <PencilIcon />
      </button>
    )
  }

  return (
    <span className={styles.editor}>
      <input
        ref={inputRef}
        className={styles.input}
        value={draft}
        maxLength={MAX_NAME_LEN}
        placeholder={placeholder}
        aria-label="Nom de la zone"
        disabled={saving}
        autoFocus
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault()
            void save()
          } else if (e.key === 'Escape') {
            e.preventDefault()
            cancel()
          }
        }}
      />
      <button
        type="button"
        className={`${styles.action} ${styles.ok}`}
        title="Valider"
        aria-label="Valider le nom"
        onClick={() => void save()}
        disabled={saving}
      >
        ✓
      </button>
      <button
        type="button"
        className={`${styles.action} ${styles.cancel}`}
        title="Annuler"
        aria-label="Annuler le renommage"
        onClick={cancel}
        disabled={saving}
      >
        ✕
      </button>
      {error && (
        <span className={styles.error} role="alert">
          {error}
        </span>
      )}
    </span>
  )
}
