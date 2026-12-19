export type Token = { text: string; color: string; isItalic: boolean; isBold: boolean }

/** Whether a language gets its colors only once startOniguruma has finished. */
export declare const needsOniguruma: (language: string) => boolean

/** Starts onig.wasm, instantiated with the imports it needs. */
export declare const startOniguruma: (
  instantiate: (imports: WebAssembly.Imports) => WebAssembly.Exports,
) => Promise<void>

/** The code's lines in VS Code's Dracula colors, or null for a language it can't color. */
export declare const highlight: (code: string, language: string) => Token[][] | null
