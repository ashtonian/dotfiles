// The languages the mod colors, by Shiki's names. Each brings the grammars it
// embeds. Left out for their GPL licence: nginx, ada, gnuplot, org, racket.
export const LANGUAGES = [
  'astro', 'awk', 'bat', 'c', 'cmake', 'cpp', 'csharp', 'css', 'csv', 'dart', 'diff', 'docker', 'dotenv', 'fish',
  'git-commit', 'git-rebase', 'go', 'graphql', 'groovy', 'haskell', 'hcl', 'html', 'http', 'ini', 'java', 'javascript',
  'jinja', 'json', 'jsonc', 'jsonl', 'jsx', 'kotlin', 'less', 'log', 'lua', 'make', 'markdown', 'mermaid', 'nix',
  'objective-c', 'perl', 'php', 'powershell', 'prisma', 'proto', 'python', 'r', 'regexp', 'ruby', 'rust', 'scala',
  'scss', 'shellscript', 'shellsession', 'solidity', 'sql', 'ssh-config', 'svelte', 'swift', 'systemd', 'terraform',
  'toml', 'tsx', 'typescript', 'vim', 'vue', 'xml', 'yaml', 'zig',
]

// VS Code's own regular expression engine, Oniguruma, colors these. JavaScript's
// gives all others the same colors, as npm run check proves, and starts up to
// four times faster: Claude Code runs a mod's WebAssembly slowly.
export const NEEDS_ONIGURUMA = ['cpp']
