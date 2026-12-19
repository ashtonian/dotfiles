export type RichMarkdown = { surface: RenderSurface; text: string; columns: number }

// What the prismantis mod adds to `$`. It is absent while that mod is not
// installed, and a call to it throws.
declare module 'claude-code' {
  interface EngineInterface {
    prismantis?: {
      /** The markdown drawn in its theme, or undefined when it holds nothing it draws. */
      markdown: (args: RichMarkdown) => Promise<RenderElement | undefined>
    }
  }
}
