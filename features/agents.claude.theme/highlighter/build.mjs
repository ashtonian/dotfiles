// Writes what the mod's hooks folder holds of Shiki: highlighter.mjs with its
// types, the regular expression engine onig.wasm, a file for each grammar in
// languages/, and their licences.
import { copyFile, mkdir, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import { wasmBinaryPromise } from 'shiki/wasm'
import { build } from 'esbuild'

import { LANGUAGES } from './languages.mjs'

const HOOKS = '../home/.claude/skills/dracula-stream/hooks'
// Claude Code does not read a larger module.
const LARGEST_MODULE = 1_048_576
const BUILT_BY = '// Built by features/agents.claude.theme/highlighter (npm run build).'
const FREE = new Set(['MIT', 'Apache-2.0', 'BSD-3-Clause', 'MPL-2.0', 'ISC', 'TextMate'])
// tm-grammars has no licence for these; their repositories' READMEs do.
const TEXTMATE = { 'ssh-config': 'ssh-config.tmbundle', toml: 'toml.tmbundle', yaml: 'yaml.tmbundle' }
const TEXTMATE_LICENCE = `Permission to copy, use, modify, sell and distribute this
software is granted. This software is provided "as is" without
express or implied warranty, and with no claim as to its
suitability for any purpose.`
// Its repository states no licence. C++ and Ruby color shaders with it.
const UNLICENSED = 'glsl'

const here = name => fileURLToPath(new URL(name, import.meta.url))

const writeModule = async (path, source) => {
  const size = Buffer.byteLength(source)
  if (size > LARGEST_MODULE) {
    throw new Error(`${path} is ${size} bytes; a mod's module may have ${LARGEST_MODULE}`)
  }
  await writeFile(path, source)
}

/** The licence of each grammar's source, as tm-grammars collects them. */
const readNotices = async () => {
  const notice = await readFile(here('node_modules/tm-grammars/NOTICE'), 'utf8')
  const notices = new Map()
  for (const part of notice.split(/^={20,}\n/m)) {
    const files = /^Files:\s+(.+)$/m.exec(part)?.[1] ?? ''
    const licence = /^SPDX:\s+(\S+)$/m.exec(part)?.[1] ?? 'none'
    for (const file of files.split(', ').filter(name => name.endsWith('.json'))) {
      notices.set(file.slice(0, -'.json'.length), { licence, text: part.trimEnd() })
    }
  }
  for (const [name, repository] of Object.entries(TEXTMATE)) {
    const text = `Files:   ${name}.json\nSource:  https://github.com/textmate/${repository}\n\n${TEXTMATE_LICENCE}`
    notices.set(name, { licence: 'TextMate', text })
  }
  return notices
}

export const readGrammars = async language => {
  const { default: grammars } = await import(`shiki/langs/${language}.mjs`)
  return grammars
    .filter(grammar => grammar.name !== UNLICENSED)
    .map(grammar => ({ ...grammar, embeddedLangs: grammar.embeddedLangs?.filter(name => name !== UNLICENSED) }))
}

const buildLanguages = async folder => {
  const grammars = new Map()
  const languages = {}
  for (const language of LANGUAGES) {
    const needed = await readGrammars(language)
    for (const grammar of needed) {
      grammars.set(grammar.name, grammar)
    }
    languages[needed.at(-1).name] = needed.map(grammar => grammar.name)
  }

  const notices = await readNotices()
  const texts = new Set()
  for (const name of grammars.keys()) {
    const { licence, text } = notices.get(name) ?? { licence: 'none' }
    if (!FREE.has(licence)) {
      throw new Error(`${name}: its licence is ${licence}`)
    }
    texts.add(text)
  }

  await mkdir(folder, { recursive: true })
  const names = [...grammars.keys()].sort()
  for (const name of names) {
    const json = JSON.stringify(JSON.stringify(grammars.get(name)))
    await writeModule(`${folder}/${name}.mjs`, `${BUILT_BY}\nexport default ${json}\n`)
  }
  const aliases = {}
  for (const language of Object.keys(languages)) {
    for (const alias of grammars.get(language).aliases ?? []) {
      aliases[alias] = language
    }
  }
  const imports = names.map((name, index) => `import g${index} from './${name}.mjs'\n`).join('')
  const table = names.map((name, index) => `  ${JSON.stringify(name)}: g${index},\n`).join('')
  const rows = Object.entries(languages).map(([name, needed]) => `  ${JSON.stringify(name)}: ${JSON.stringify(needed)},\n`)
  await writeModule(
    `${folder}/index.mjs`,
    `${BUILT_BY}\n${imports}\n// Each grammar's JSON, by name.\nexport const grammars = {\n${table}}\n\n` +
      `// The grammars a language needs, its own last.\nexport const languages = {\n${rows.join('')}}\n\n` +
      `export const aliases = ${JSON.stringify(aliases, null, 2)}\n`,
  )
  await writeFile(`${folder}/NOTICE`, `The grammars in this folder come from these projects.\n\n${[...texts].sort().join('\n\n')}\n`)
  return Object.keys(languages).length
}

/** Builds into a folder that holds nothing else of the build's. */
export const bundle = async folder => {
  await rm(`${folder}/languages`, { recursive: true, force: true })
  const count = await buildLanguages(`${folder}/languages`)
  const outfile = `${folder}/highlighter.mjs`
  await build({
    entryPoints: [here('highlighter.ts')],
    outfile,
    bundle: true,
    charset: 'utf8',
    external: ['./languages/index.mjs'],
    format: 'esm',
    legalComments: 'none',
    minify: true,
    target: 'es2024',
    banner: { js: `${BUILT_BY} Shiki, MIT: LICENSE.shiki.` },
  })
  const { size } = await stat(outfile)
  if (size > LARGEST_MODULE) {
    throw new Error(`${outfile} is ${size} bytes; a mod's module may have ${LARGEST_MODULE}`)
  }
  await writeFile(`${folder}/onig.wasm`, await wasmBinaryPromise)
  await copyFile(here('highlighter.d.mts'), `${folder}/highlighter.d.mts`)
  await copyFile(here('node_modules/shiki/LICENSE'), `${folder}/LICENSE.shiki`)
  return { count, size }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { count, size } = await bundle(here(HOOKS))
  console.log(`${count} languages; highlighter.mjs: ${size} bytes`)
}
