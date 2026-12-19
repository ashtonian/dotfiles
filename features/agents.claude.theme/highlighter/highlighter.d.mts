export type Token = { text: string; color: string; isItalic: boolean; isBold: boolean }

/** The code's lines in VS Code's Dracula colors, or null for a language not bundled. */
export declare const highlight: (code: string, language: string) => Token[][] | null
