import { readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  define: {
    __CARLO_CHANGELOG__: JSON.stringify(readFileSync(new URL('../CHANGELOG.md', import.meta.url), 'utf8')),
  },
  server: { proxy: { '/api': 'http://localhost:8000' } },
  test: { environment: 'jsdom' },
})
