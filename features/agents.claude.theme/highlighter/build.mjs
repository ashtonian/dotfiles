// Writes the mod's highlighter.mjs, with its types and Shiki's licence beside it.
import { copyFile, stat } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import { build } from 'esbuild'

const HOOKS = '../home/.claude/skills/dracula-stream/hooks'
// Claude Code does not read a larger module.
const LARGEST_MODULE = 1_048_576

const here = name => fileURLToPath(new URL(name, import.meta.url))

export const bundle = async outfile => {
  await build({
    entryPoints: [here('highlighter.ts')],
    outfile,
    bundle: true,
    charset: 'utf8',
    format: 'esm',
    legalComments: 'none',
    minify: true,
    target: 'es2024',
    banner: { js: '// Built by features/agents.claude.theme/highlighter (npm run build). Shiki, MIT: LICENSE.shiki.' },
  })
  const { size } = await stat(outfile)
  if (size > LARGEST_MODULE) {
    throw new Error(`${outfile} is ${size} bytes; a mod's module may have ${LARGEST_MODULE}`)
  }
  return size
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const size = await bundle(here(`${HOOKS}/highlighter.mjs`))
  await copyFile(here('highlighter.d.mts'), here(`${HOOKS}/highlighter.d.mts`))
  await copyFile(here('node_modules/shiki/LICENSE'), here(`${HOOKS}/LICENSE.shiki`))
  console.log(`highlighter.mjs: ${size} bytes`)
}
