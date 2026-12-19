// Checks the committed highlighter: it is what this source builds, and it colors
// each bundled language as VS Code's own regular expression engine does.
import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { createHighlighterCore } from 'shiki/core'
import { createOnigurumaEngine } from 'shiki/engine/oniguruma'
import dracula from 'shiki/themes/dracula.mjs'

import { bundle, readGrammars } from './build.mjs'
import { LANGUAGES } from './languages.mjs'
import { highlight, startOniguruma } from '../home/.claude/skills/dracula-stream/hooks/highlighter.mjs'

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
  astro: '---\nconst a = 1\n---\n<div class="a">{a > 0 && <b>{a}</b>}</div>\n<style>.a { color: red }</style>',
  awk: 'BEGIN { FS = "," } $1 > 3 { n += $2; print n, "x" } # c\nfunction f(a) { return a }',
  bat: '@echo off\nset X=1\nif "%X%"=="1" (echo hi) else goto :end\nREM c\n:end',
  c: '#include <stdio.h>\n#define N 3\nstatic int f(const char *s) { for (int i = 0; i < N; i++) printf("%d\\n", i); return 0; } // c',
  cmake: 'cmake_minimum_required(VERSION 3.20)\nset(A "b" CACHE STRING "c") # c\nif(NOT WIN32)\n  add_executable(x main.c)\nendif()',
  cpp: 'template <typename T> class A : public B { public: auto f(T&& x) const -> int { return std::move(x) + 1u; } }; // c',
  csharp: 'public async Task<int> F(string? s) { var x = $"a{s}"; return await G(x) ?? 1; } // c',
  csv: 'a,b,c\n1,"x, y",3',
  dart: "class A extends B { final int x; Future<String> f() async => 'a$x'; } // c",
  dotenv: '# c\nA=1\nexport B="x y"',
  fish: 'function f --argument x\n  if test $x -gt 1; echo "a $x"; end # c\nend',
  'git-commit': 'feat: a\n\nbody\n# Please enter\n#\tmodified:   a.go',
  'git-rebase': 'pick 1234567 a message\nsquash 89abcde b # c',
  graphql: 'query Q($id: ID!) { user(id: $id) { ...F name @include(if: true) } } # c\ntype A implements B { x: [Int!]! }',
  groovy: "def f(x) { return x ?: 'a' } // c\nplugins { id 'java' version '1' }",
  haskell: 'module A where\nf :: Int -> Maybe String\nf x | x > 1 = Just "a" -- c\n    | otherwise = Nothing',
  http: 'GET /a?b=1 HTTP/1.1\nHost: example.com\nAccept: */*',
  java: 'public final class A<T> implements B { @Override public int f(String s) throws E { return s == null ? 0 : 1; } } // c',
  jinja: '{% for x in xs if x.y %}{{ x.name | upper }}{% endfor %}{# c #}',
  jsonc: '{\n  // c\n  "a": [1, true]\n}',
  jsonl: '{"a": 1}\n{"a": null}',
  jsx: 'const A = ({ n }) => <Box width={n} {...p}>hi {n > 1 ? "a" : null}</Box> // c',
  kotlin: 'data class A(val x: Int?) { suspend fun f(): String = "a${x ?: 1}" } // c',
  less: '@c: #fff;\n.a { .m(); &:hover { color: darken(@c, 10%); } } // c',
  log: '2026-01-02 03:04:05 ERROR [main] a.b: failed "x" 42\nINFO ok',
  lua: 'local function f(x) -- c\n  if x ~= nil then return "a" .. x, #t end\nend',
  mermaid: 'flowchart LR\n  A[Start] --> B{Is it?}\n  B -->|yes| C\n  %% c',
  nix: '{ pkgs ? import <nixpkgs> {} }: let x = "a${y}"; in pkgs.mkShell { buildInputs = [ pkgs.go ]; } # c',
  'objective-c': '@interface A : NSObject\n- (void)f:(NSString *)s { [self g:@"a" b:1]; } // c\n@end',
  perl: 'my %h = (a => 1); # c\nif ($s =~ /^a(\\d+)/) { print "x $1\\n"; }',
  php: '<?php\nfunction f(?int $x): string { return "a{$x}" . $this->b[0]; } // c\n?>\n<b>hi</b>',
  powershell: 'function F { param([string]$A) if ($A -eq "x") { Write-Host "a $A" } } # c',
  prisma: 'model A {\n  id Int @id @default(autoincrement()) // c\n  b  B[]\n}',
  proto: 'syntax = "proto3";\nmessage A { repeated string b = 1; map<string, int32> c = 2; } // c\nservice S { rpc F(A) returns (stream A); }',
  r: 'f <- function(x, n = 1L) { x %>% filter(a > n) } # c\ny <- c("a", TRUE, NA)',
  regexp: '^(?:a|b)+[^c-d]\\d{2,3}(?<n>x)$',
  ruby: 'class A < B\n  attr_reader :x\n  def f(a, b: 1) = "a#{a}" # c\nend\nputs [1, 2].map { |n| n * 2 }',
  scala: 'case class A(x: Int) extends B { def f[T](t: T): Option[T] = Some(t).filter(_ != null) } // c',
  scss: '$c: #fff;\n@mixin m($x) { margin: $x; }\n.a { &:hover { @include m(1px); color: $c; } } // c',
  shellsession: '$ ls -la | head\ntotal 0\n$ echo "a"',
  solidity: 'pragma solidity ^0.8.0;\ncontract A is B { mapping(address => uint256) public x; function f() external view returns (uint) { return x[msg.sender]; } } // c',
  'ssh-config': 'Host a *.b\n  HostName example.com\n  Port 22 # c\n  IdentityFile ~/.ssh/id',
  svelte: '<script lang="ts">\n  let a: number = 1\n</script>\n{#if a > 0}<b on:click={f}>{a}</b>{/if}\n<style>b { color: red }</style>',
  swift: 'struct A: B { let x: Int?; func f(_ s: String) async throws -> [Int] { guard let x else { return [] }; return [x, 1] } } // c',
  systemd: '[Unit]\nDescription=a\n[Service]\nExecStart=/bin/a --b\nRestart=on-failure\n# c',
  terraform: 'variable "a" { type = string }\nresource "x" "y" { count = var.a == "b" ? 1 : 0 } # c',
  vim: '" c\nset number\nfunction! F(x) abort\n  let l:a = a:x . "b"\n  return l:a\nendfunction',
  vue: '<script setup lang="ts">\nconst a = ref<number>(1)\n</script>\n<template><b v-if="a > 0" @click="f">{{ a }}</b></template>\n<style scoped>b { color: red }</style>',
  xml: '<?xml version="1.0"?>\n<a b="c"><!-- d --><e>f &amp; g</e></a>',
  zig: 'const std = @import("std");\npub fn f(x: ?u32) !void { if (x) |v| std.debug.print("{d}\\n", .{v}); } // c',
}

const hooks = fileURLToPath(new URL('../home/.claude/skills/dracula-stream/hooks', import.meta.url))
const engine = await WebAssembly.compile(await readFile(join(hooks, 'onig.wasm')))
await startOniguruma(imports => new WebAssembly.Instance(engine, imports).exports)

const languages = Object.keys(SAMPLES)
const grammars = await Promise.all(languages.map(readGrammars))
const reference = await createHighlighterCore({
  themes: [dracula],
  langs: grammars,
  engine: await createOnigurumaEngine(import('shiki/wasm')),
})
// The two split a line into tokens differently, so each character's color counts.
const colors = lines =>
  lines
    .map(line => line.flatMap(({ color, text }) => [...text].map(c => (c.trim() === '' ? ' ' : c + color))).join(''))
    .join('\n')

const failures = LANGUAGES.filter(language => !(language in SAMPLES)).map(language => `${language}: no sample`)
for (const language of languages) {
  const code = SAMPLES[language]
  const expected = reference.codeToTokensBase(code, { lang: language, theme: 'dracula' })
  const expectedLines = expected.map(line => line.map(({ color, content }) => ({ color, text: content })))
  if (colors(highlight(code, language) ?? []) !== colors(expectedLines)) {
    failures.push(`${language}: not the colors VS Code gives it`)
  }
}

const listFiles = async folder => {
  const entries = await readdir(folder, { recursive: true, withFileTypes: true })
  return entries.filter(entry => entry.isFile()).map(entry => join(entry.parentPath, entry.name).slice(folder.length + 1))
}

const fresh = await mkdtemp(join(tmpdir(), 'highlighter-'))
try {
  await bundle(fresh)
  const [built, stored] = await Promise.all([listFiles(fresh), listFiles(join(hooks, 'languages'))])
  const extra = stored.map(file => join('languages', file)).filter(file => !built.includes(file))
  const current = await Promise.all(
    built.map(async file => {
      const [now, then] = await Promise.all([readFile(join(fresh, file)), readFile(join(hooks, file)).catch(() => null)])
      return then !== null && now.equals(then)
    }),
  )
  const stale = [...built.filter((_, index) => !current[index]), ...extra]
  if (stale.length > 0) {
    failures.push(`not what this source builds, run npm run build: ${stale.join(', ')}`)
  }
} finally {
  await rm(fresh, { recursive: true })
}

if (failures.length > 0) {
  console.error(failures.join('\n'))
  process.exit(1)
}
console.log(`${languages.length} languages match, and the build is current`)
