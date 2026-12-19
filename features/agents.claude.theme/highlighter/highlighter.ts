// VS Code's grammars and its Dracula theme, run by Shiki. build.mjs bundles this
// into the mod, which cannot import packages.
import { createHighlighterCoreSync } from 'shiki/core'
import { createJavaScriptRegexEngine } from 'shiki/engine/javascript'
import css from 'shiki/langs/css.mjs'
import diff from 'shiki/langs/diff.mjs'
import docker from 'shiki/langs/docker.mjs'
import go from 'shiki/langs/go.mjs'
import hcl from 'shiki/langs/hcl.mjs'
import html from 'shiki/langs/html.mjs'
import ini from 'shiki/langs/ini.mjs'
import javascript from 'shiki/langs/javascript.mjs'
import json from 'shiki/langs/json.mjs'
import make from 'shiki/langs/make.mjs'
import markdown from 'shiki/langs/markdown.mjs'
import python from 'shiki/langs/python.mjs'
import rust from 'shiki/langs/rust.mjs'
import shellscript from 'shiki/langs/shellscript.mjs'
import sql from 'shiki/langs/sql.mjs'
import toml from 'shiki/langs/toml.mjs'
import tsx from 'shiki/langs/tsx.mjs'
import yaml from 'shiki/langs/yaml.mjs'
import dracula from 'shiki/themes/dracula.mjs'

import type { Token } from './highlighter.d.mts'

const ITALIC = 1
const BOLD = 2
// The TSX grammar reads TypeScript too, which keeps the bundle within a module's
// size limit. Only <T>x casts look different.
const ALIASES = {
  typescript: 'tsx', ts: 'tsx', mts: 'tsx', cts: 'tsx', terraform: 'hcl', tf: 'hcl', jsonc: 'json', console: 'shellscript',
}

const shiki = createHighlighterCoreSync({
  themes: [dracula],
  langs: [
    css, diff, docker, go, hcl, html, ini, javascript, json, make, markdown, python, rust, shellscript, sql, toml,
    tsx, yaml,
  ],
  langAlias: ALIASES,
  engine: createJavaScriptRegexEngine(),
})
const languages = new Set([...shiki.getLoadedLanguages(), ...Object.keys(ALIASES)])

export const highlight = (code: string, language: string): Token[][] | null => {
  if (!languages.has(language)) {
    return null
  }
  const lines = shiki.codeToTokensBase(code, { lang: language, theme: 'dracula', tokenizeMaxLineLength: 2_000 })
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
