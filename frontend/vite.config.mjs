import { readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

const test = { environment: 'jsdom' }
// CARLO validation collects JUnit evidence; local npm test stays unchanged without the variable.
if (process.env.CARLO_TEST_REPORT_DIR) {
  test.reporters = ['default', 'junit']
  test.outputFile = { junit: `${process.env.CARLO_TEST_REPORT_DIR}/vitest.xml` }
}

export default defineConfig({
  plugins: [react()],
  define: {
    __CARLO_CHANGELOG__: JSON.stringify(readFileSync(new URL('../CHANGELOG.md', import.meta.url), 'utf8')),
  },
  server: { proxy: { '/api': 'http://localhost:8000' } },
  test,
})
