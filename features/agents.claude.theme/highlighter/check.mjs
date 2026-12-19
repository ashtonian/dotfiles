// Checks the committed highlighter.mjs: it is what this source builds, and it
// colors each bundled language as VS Code's own regular expression engine does.
import { readFile, rm } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import { createHighlighterCore } from 'shiki/core'
import { createOnigurumaEngine } from 'shiki/engine/oniguruma'
import dracula from 'shiki/themes/dracula.mjs'

import { bundle } from './build.mjs'
import { highlight } from '../home/.claude/skills/dracula-stream/hooks/highlighter.mjs'

const SAMPLES = {
  css: '.a > b:hover { color: #fff; margin: 0 1px } /* c */',
  diff: '--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-old\n+new\n ctx',
  docker: 'FROM golang:1.25 AS b\nRUN go build ./... && echo hi\nCOPY --from=b /a /b',
  go: 'package main\n\n// Run does it.\nfunc (s *T) Run(n int) (int, error) {\n\tif n > 42 { return 0, fmt.Errorf("%d: %w", n, err) }\n\treturn n, nil\n}',
  hcl: 'resource "a" "b" {\n  x = var.y # c\n  n = 3\n}',
  html: '<div class="a"><!-- c --><script>let a = 1</script></div>',
  ini: '[a]\nx=1\n; c',
  javascript: 'const f = async (a, b = 1) => { const x = `a${b}`; return a[0] ?? null } // c',
  json: '{"a": [1, true, null], "b": {"c": "d"}}',
  make: 'X := 1\na: b\n\t@echo $(X)',
  markdown: '# T\n\n**b** `c` [l](http://x)\n\n- a\n\n> q',
  python: 'class A(B):\n    """doc"""\n    def f(self, x: int = 1) -> str:\n        return f"{x!r} {self.y}"  # c',
  rust: 'fn main() -> Result<(), E> { let x: u32 = 42; println!("{x}"); Ok(()) } // c',
  shellscript: 'git commit -m "fix: $x" && rg -n foo ./src | head -$N # note\nfor f in *.go; do gofmt -l "$f"; done\ncat <<EOT > a\nhi $USER\nEOT\nif [[ -f x ]]; then FOO=1 make -C d 2>&1; fi',
  sql: "SELECT a, count(*) FROM t WHERE x = 'y' GROUP BY a; -- c",
  toml: '[a.b]\nx = 1 # c\ny = ["a", true]\n',
  tsx: 'const A = ({ n }: { n: number }) => <Box width={n}>hi {n > 1 ? "a" : null}</Box>',
  typescript: 'export const f = async <T,>(a: T[], b = 1): Promise<T | null> => { const x = `a${b}`; return a[0] ?? null } // c',
  yaml: 'a: 1\nb:\n  - x: "y" # c\n  - *ref\nc: |\n  text',
}

const languages = Object.keys(SAMPLES)
const grammars = await Promise.all(languages.map(language => import(`shiki/langs/${language}.mjs`)))
const reference = await createHighlighterCore({
  themes: [dracula],
  langs: grammars.map(grammar => grammar.default),
  engine: await createOnigurumaEngine(import('shiki/wasm')),
})
// The two split a line into tokens differently, so each character's color counts.
const colors = lines =>
  lines
    .map(line => line.flatMap(({ color, text }) => [...text].map(c => (c.trim() === '' ? ' ' : c + color))).join(''))
    .join('\n')

const failures = []
for (const language of languages) {
  const code = SAMPLES[language]
  const expected = reference.codeToTokensBase(code, { lang: language, theme: 'dracula' })
  const expectedLines = expected.map(line => line.map(({ color, content }) => ({ color, text: content })))
  if (colors(highlight(code, language) ?? []) !== colors(expectedLines)) {
    failures.push(`${language}: not the colors VS Code gives it`)
  }
}

const fresh = fileURLToPath(new URL('fresh.mjs', import.meta.url))
await bundle(fresh)
const committed = new URL('../home/.claude/skills/dracula-stream/hooks/highlighter.mjs', import.meta.url)
const [built, stored] = await Promise.all([readFile(fresh), readFile(committed)])
await rm(fresh)
if (!built.equals(stored)) {
  failures.push('highlighter.mjs is not what this source builds: run npm run build')
}

if (failures.length > 0) {
  console.error(failures.join('\n'))
  process.exit(1)
}
console.log(`${languages.length} languages match, and the bundle is current`)
