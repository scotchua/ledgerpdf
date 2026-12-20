// Regression: desktop accessible export must not hardcode en-US. Blank or
// whitespace language is omitted (source language, English fallback); an
// explicit BCP-47 value and the separate title are preserved.
// Static source check; run: node app/scripts/verify-accessible-lang-default.mjs
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import assert from 'node:assert/strict'

const root = join(dirname(fileURLToPath(import.meta.url)), '..', 'src', 'renderer', 'src')
const app = readFileSync(join(root, 'App.tsx'), 'utf8')
const pre = readFileSync(join(root, 'components', 'SendOutPreflight.tsx'), 'utf8')

assert.doesNotMatch(app, /en-US/, 'App.tsx must not hardcode en-US')
assert.doesNotMatch(pre, /en-US/, 'SendOutPreflight.tsx must not default to en-US')
assert.match(app, /const \[accessibleLang, setAccessibleLang\] = useState\(''\)/, 'initial is empty')
assert.match(app, /setAccessibleLang\(''\)/, 'reset on reopen is empty')
const uses = app.match(/accessibleExportMeta\(accessibleTitle, accessibleLang\)/g) ?? []
assert.equal(uses.length, 2, 'both normal and attention/confirm paths use the helper')
assert.doesNotMatch(app, /accessibleLang\.trim\(\) \|\|/, 'no inline fallback')
assert.match(pre, /source language[\s\S]{0,60}English/, 'guidance text present')

// Evaluate the helper itself.
const m = pre.match(/export function accessibleExportMeta[\s\S]*?\n}\n/)
assert.ok(m, 'helper present')
const body = m[0].replace('export function', 'function').replace(/\(title: string, lang: string\): \{[^}]*\}/, '(title, lang)')
const fn = new Function(`${body}; return accessibleExportMeta`)()
assert.deepEqual(fn('', ''), {})
assert.deepEqual(fn('  ', ' \t '), {})
assert.ok(!('lang' in fn('T', '   ')))
assert.deepEqual(fn(' Title ', ''), { title: 'Title' })
assert.deepEqual(fn('', ' fr-CA '), { lang: 'fr-CA' })
assert.deepEqual(fn('T', 'de'), { title: 'T', lang: 'de' })
console.log('accessible-lang-default: ok')
