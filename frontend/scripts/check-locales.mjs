import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { API } from 'typescript/unstable/sync'
import * as ts from 'typescript/unstable/ast'

const root = fileURLToPath(new URL('../', import.meta.url))
const en = JSON.parse(readFileSync(`${root}src/locales/en.json`, 'utf8'))
const it = JSON.parse(readFileSync(`${root}src/locales/it.json`, 'utf8'))
const placeholders = value => [...new Set(value.match(/\{[A-Za-z0-9_]+\}/g) || [])].sort()
assert.deepEqual(Object.keys(en).sort(), Object.keys(it).sort(), 'Locale keys must match')
for (const key of Object.keys(en)) {
  assert.equal(typeof en[key], 'string', `English message ${key} must be a string`)
  assert.equal(typeof it[key], 'string', `Italian message ${key} must be a string`)
  assert.deepEqual(placeholders(en[key]), placeholders(it[key]), `Placeholder mismatch: ${key}`)
}
const api = new API({ cwd: root })
const snapshot = api.updateSnapshot({ openProjects: [`${root}tsconfig.json`] })
try {
  const program = snapshot.getProject(`${root}tsconfig.json`).program
  for (const file of readdirSync(`${root}src`).filter(name => /\.(tsx?|jsx?)$/.test(name) && !name.includes('.test.'))) {
    const source = program.getSourceFile(`${root}src/${file}`)
    if (!source) continue
    function check(node) {
      if (ts.isCallExpression(node) && ['t', 'tr', 'p'].includes(node.expression.getText(source))) {
        const key = node.arguments[0]
        if (key && ts.isStringLiteral(key)) assert.ok(key.text in en || `${key.text}.one` in en, `${file}: unknown translation key ${key.text}`)
      }
      if (ts.isJsxText(node)) assert.ok(!/[A-Za-zÀ-ž]/.test(node.text), `${file}: UI text must be in locale files: ${node.text.trim()}`)
      if (ts.isJsxAttribute(node) && ['aria-label', 'title', 'placeholder', 'alt'].includes(node.name.getText(source)) && node.initializer && ts.isStringLiteral(node.initializer)) {
        assert.ok(!/[A-Za-zÀ-ž]/.test(node.initializer.text), `${file}: localized attribute required: ${node.name.getText(source)}`)
      }
      node.forEachChild(check)
    }
    check(source)
  }
} finally { snapshot.dispose(); api.close() }
console.log(`Locales checked: ${Object.keys(en).length} messages in English and Italian`)
