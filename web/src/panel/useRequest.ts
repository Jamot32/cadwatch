import { useEffect, useState } from 'preact/hooks'

// Snapshot readers are keyed by sequence so scrubbing never shows a stale response.
export function useRequest<T>(load: () => Promise<T>) {
  const [value, setValue] = useState<T>()
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    load().then(
      (data) => {
        if (active) setValue(data)
      },
      () => {
        if (active) setFailed(true)
      },
    )
    return () => {
      active = false
    }
  }, [attempt])
  return {
    value,
    failed,
    retry: () => {
      setFailed(false)
      setAttempt(attempt + 1)
    },
  }
}
