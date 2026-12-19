import type { EngineInterface } from 'claude-code'

import { needsOniguruma, startOniguruma } from './highlighter.mjs'

let started: Promise<void> | undefined

// Declared functions: Claude Code follows `$` into another file only through one.
async function start($: EngineInterface): Promise<void> {
  try {
    const module = await $.wasm.compile('./onig.wasm')
    await startOniguruma(imports => new WebAssembly.Instance(module, imports).exports)
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    $.ui.log(`C++ has no colors: starting onig.wasm: ${reason}`, { to: 'debug' })
  }
}

/** Resolves once these languages can be colored, or never will be in this session. */
export async function prepareLanguages($: EngineInterface, languages: readonly string[]): Promise<void> {
  if (languages.some(needsOniguruma)) {
    started ??= start($)
    await started
  }
}
