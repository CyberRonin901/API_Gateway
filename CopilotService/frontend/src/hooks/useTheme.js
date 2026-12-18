import { useCallback, useState } from 'react'

const STORAGE_KEY = 'copilot-theme'

export function useTheme() {
  const [theme, setTheme] = useState(() =>
    document.documentElement.classList.contains('dark') ? 'dark' : 'light',
  )

  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next = prev === 'dark' ? 'light' : 'dark'
      document.documentElement.classList.toggle('dark', next === 'dark')
      localStorage.setItem(STORAGE_KEY, next)
      return next
    })
  }, [])

  return {
    theme,
    isDark: theme === 'dark',
    toggleTheme,
  }
}
