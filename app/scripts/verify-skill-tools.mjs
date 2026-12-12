// Every MCP tool a LedgerPDF agent skill names must be a real tool, so a renamed or removed
// tool cannot leave a skill telling an agent to call something that is not there.
// A name followed by "tools" (e.g. "form_author tools") names a family: some tool must start with it.
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const server = readFileSync(path.join(here, '../src/mcp/server.ts'), 'utf8')
const tools = new Set([...server.matchAll(/registerTool\(\s*'([a-z_]+)'/g)].map((m) => m[1]))
if (tools.size < 50) throw new Error(`found only ${tools.size} registered tools; the pattern is stale`)

const skillsDir = path.join(here, '../../skills')
const prefixes = ['binder_', 'pdf_', 'form_', 'text_highlight_', 'native_note_', 'comment_', 'bookmark_']
const problems = []
let checked = 0
for (const skill of readdirSync(skillsDir)) {
  const file = path.join(skillsDir, skill, 'SKILL.md')
  let text
  try { text = readFileSync(file, 'utf8') } catch { continue }
  for (const match of text.matchAll(/\b([a-z]+(?:_[a-z]+)+)\b(\s+tools)?/g)) {
    const [, name, family] = match
    if (!prefixes.some((p) => name.startsWith(p))) continue
    checked += 1
    const ok = family ? [...tools].some((t) => t === name || t.startsWith(`${name}_`)) : tools.has(name)
    if (!ok) problems.push(`${skill}: ${name}${family ? ' tools' : ''}`)
  }
}
if (checked === 0) throw new Error('no tool names found in skills; the skills folder moved?')
if (problems.length) {
  console.error(`Skills name tools that do not exist:\n  ${problems.join('\n  ')}`)
  process.exit(1)
}
console.log(`PASS skill tool names: ${checked} mentions across skills all name registered tools (${tools.size} tools)`)
