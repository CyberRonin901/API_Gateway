import { useCallback, useState } from 'react'

const STORAGE_KEY = 'copilot-theme'

export function useTheme() {
  const [isDark, setIsDark] = useState(() => document.documentElement.classList.contains('dark'))

  const toggleTheme = useCallback(() => {
    setIsDark((prev) => {
      const nextDark = !prev
      document.documentElement.classList.toggle('dark', nextDark)
      localStorage.setItem(STORAGE_KEY, nextDark ? 'dark' : 'light')
      return nextDark
    })
  }, [])

  return { isDark, toggleTheme }
}
