import { readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'mrs-ide-skill'
export const inject = ['skills']

/**
 * Parse the small YAML frontmatter subset used by SKILL.md.
 * Supports `name:` and quoted/unquoted `description:` values.
 */
function parseFrontmatter(raw) {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/.exec(raw)
  if (!match) throw new Error('skills/mrs-ide/SKILL.md is missing YAML frontmatter')

  const meta = {}
  for (const line of match[1].split(/\r?\n/)) {
    const entry = /^([A-Za-z0-9_-]+):\s*(.*)$/.exec(line)
    if (!entry) continue
    let value = entry[2].trim()
    if (
      value.length >= 2 &&
      ((value.startsWith('"') && value.endsWith('"')) ||
        (value.startsWith("'") && value.endsWith("'")))
    ) {
      value = value.slice(1, -1)
    }
    meta[entry[1]] = value
  }

  return { meta, content: match[2].trim() }
}

/**
 * Register the bundled `mrs-ide` skill with the DSH skill registry, so installing
 * this bundle makes both the MCP tools and the skill available.
 */
export function apply(ctx) {
  const directory = dirname(fileURLToPath(import.meta.url))
  const skillPath = join(directory, 'skills', 'mrs-ide', 'SKILL.md')
  const { meta, content } = parseFrontmatter(readFileSync(skillPath, 'utf8'))

  if (!meta.name || !meta.description) {
    throw new Error('skills/mrs-ide/SKILL.md needs name and description in its frontmatter')
  }

  ctx.skills.register({
    name: meta.name,
    description: meta.description,
    source: 'bundled',
    path: skillPath,
    resourceBase: { kind: 'directory', path: dirname(skillPath) },
    content,
  })
}
