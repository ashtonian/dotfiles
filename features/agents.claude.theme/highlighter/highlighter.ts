// VS Code's grammars and Dracula theme, run by Shiki. build.mjs bundles this into
// the mod, which cannot import packages.
import { createHighlighterCoreSync } from 'shiki/core'
import type { HighlighterCore, RegexEngine } from 'shiki/core'
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript'
import { createOnigurumaEngine } from 'shiki/engine/oniguruma'
import dracula from 'shiki/themes/dracula.mjs'

import { NEEDS_ONIGURUMA } from './languages.mjs'
import { aliases, grammars, languages } from './languages/index.mjs'

import type { Token } from './highlighter.d.mts'

const ITALIC = 1
const BOLD = 2
// File extensions and names that Shiki has no alias for.
const FILES: Readonly<Record<string, string>> = {
  bashrc: 'shellscript', bazel: 'python', bzl: 'python', cc: 'cpp', conf: 'ini', cxx: 'cpp', env: 'dotenv',
  gitconfig: 'ini', gradle: 'groovy', h: 'c', hh: 'cpp', hpp: 'cpp', htm: 'html', hxx: 'cpp', kts: 'kotlin',
  m: 'objective-c', mk: 'make', mm: 'objective-c', pl: 'perl', plist: 'xml', pm: 'perl', pyi: 'python', rake: 'ruby',
  sbt: 'scala', service: 'systemd', sol: 'solidity', svg: 'xml', timer: 'systemd', xsl: 'xml', zshrc: 'shellscript',
}

type Highlighter = { core: HighlighterCore; loaded: Set<string> }

const create = (engine: RegexEngine): Highlighter => ({
  core: createHighlighterCoreSync({ themes: [dracula], langs: [], engine }),
  loaded: new Set(),
})

const native = create(createJavaScriptRegexEngine())
let oniguruma: Highlighter | undefined

export const startOniguruma = async (
  instantiate: (imports: WebAssembly.Imports) => WebAssembly.Exports,
): Promise<void> => {
  oniguruma = create(await createOnigurumaEngine({ instantiator: async imports => instantiate(imports) }))
}

/** The name of a bundled language, from that name, an alias or a file's extension. */
const nameOf = (language: string): string | undefined => {
  const name = language.toLowerCase()
  const known = aliases[name] ?? FILES[name] ?? name
  return Object.hasOwn(languages, known) ? known : undefined
}

export const needsOniguruma = (language: string): boolean => {
  const name = nameOf(language)
  return name !== undefined && NEEDS_ONIGURUMA.includes(name)
}

// A grammar is read the first time a language needs it.
const load = ({ core, loaded }: Highlighter, language: string): void => {
  if (loaded.has(language)) {
    return
  }
  const needed = languages[language].filter(name => !loaded.has(name))
  core.loadLanguageSync(needed.map(name => JSON.parse(grammars[name])))
  for (const name of needed) {
    loaded.add(name)
  }
}

export const highlight = (code: string, language: string): Token[][] | null => {
  const name = nameOf(language)
  const highlighter = needsOniguruma(language) ? oniguruma : native
  if (name === undefined || highlighter === undefined) {
    return null
  }
  load(highlighter, name)
  const lines = highlighter.core.codeToTokensBase(code, { lang: name, theme: 'dracula', tokenizeMaxLineLength: 2_000 })
  return lines.map(line => {
    const merged: Token[] = []
    for (const { color = '#F8F8F2', content, fontStyle = 0 } of line) {
      const style = fontStyle < 0 ? 0 : fontStyle
      const isItalic = (style & ITALIC) !== 0
      const isBold = (style & BOLD) !== 0
      const last = merged[merged.length - 1]
      if (last !== undefined && last.color === color && last.isItalic === isItalic && last.isBold === isBold) {
        last.text += content
      } else {
        merged.push({ text: content, color, isItalic, isBold })
      }
    }
    return merged
  })
}
