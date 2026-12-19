// Built by features/agents.claude.theme/highlighter (npm run build).
import g0 from './astro.mjs'
import g1 from './awk.mjs'
import g2 from './bat.mjs'
import g3 from './c.mjs'
import g4 from './cmake.mjs'
import g5 from './cpp.mjs'
import g6 from './cpp-macro.mjs'
import g7 from './csharp.mjs'
import g8 from './css.mjs'
import g9 from './csv.mjs'
import g10 from './dart.mjs'
import g11 from './diff.mjs'
import g12 from './docker.mjs'
import g13 from './dotenv.mjs'
import g14 from './fish.mjs'
import g15 from './git-commit.mjs'
import g16 from './git-rebase.mjs'
import g17 from './go.mjs'
import g18 from './graphql.mjs'
import g19 from './groovy.mjs'
import g20 from './haml.mjs'
import g21 from './haskell.mjs'
import g22 from './hcl.mjs'
import g23 from './html.mjs'
import g24 from './html-derivative.mjs'
import g25 from './http.mjs'
import g26 from './ini.mjs'
import g27 from './java.mjs'
import g28 from './javascript.mjs'
import g29 from './jinja.mjs'
import g30 from './jinja-html.mjs'
import g31 from './json.mjs'
import g32 from './jsonc.mjs'
import g33 from './jsonl.mjs'
import g34 from './jsx.mjs'
import g35 from './kotlin.mjs'
import g36 from './less.mjs'
import g37 from './log.mjs'
import g38 from './lua.mjs'
import g39 from './make.mjs'
import g40 from './markdown.mjs'
import g41 from './markdown-nix.mjs'
import g42 from './markdown-vue.mjs'
import g43 from './mermaid.mjs'
import g44 from './nix.mjs'
import g45 from './objective-c.mjs'
import g46 from './perl.mjs'
import g47 from './php.mjs'
import g48 from './postcss.mjs'
import g49 from './powershell.mjs'
import g50 from './prisma.mjs'
import g51 from './proto.mjs'
import g52 from './python.mjs'
import g53 from './r.mjs'
import g54 from './regexp.mjs'
import g55 from './ruby.mjs'
import g56 from './rust.mjs'
import g57 from './scala.mjs'
import g58 from './scss.mjs'
import g59 from './shellscript.mjs'
import g60 from './shellsession.mjs'
import g61 from './solidity.mjs'
import g62 from './sql.mjs'
import g63 from './ssh-config.mjs'
import g64 from './svelte.mjs'
import g65 from './swift.mjs'
import g66 from './systemd.mjs'
import g67 from './terraform.mjs'
import g68 from './toml.mjs'
import g69 from './tsx.mjs'
import g70 from './typescript.mjs'
import g71 from './viml.mjs'
import g72 from './vue.mjs'
import g73 from './vue-directives.mjs'
import g74 from './vue-interpolations.mjs'
import g75 from './vue-sfc-style-variable-injection.mjs'
import g76 from './xml.mjs'
import g77 from './yaml.mjs'
import g78 from './zig.mjs'

// Each grammar's JSON, by name.
export const grammars = {
  "astro": g0,
  "awk": g1,
  "bat": g2,
  "c": g3,
  "cmake": g4,
  "cpp": g5,
  "cpp-macro": g6,
  "csharp": g7,
  "css": g8,
  "csv": g9,
  "dart": g10,
  "diff": g11,
  "docker": g12,
  "dotenv": g13,
  "fish": g14,
  "git-commit": g15,
  "git-rebase": g16,
  "go": g17,
  "graphql": g18,
  "groovy": g19,
  "haml": g20,
  "haskell": g21,
  "hcl": g22,
  "html": g23,
  "html-derivative": g24,
  "http": g25,
  "ini": g26,
  "java": g27,
  "javascript": g28,
  "jinja": g29,
  "jinja-html": g30,
  "json": g31,
  "jsonc": g32,
  "jsonl": g33,
  "jsx": g34,
  "kotlin": g35,
  "less": g36,
  "log": g37,
  "lua": g38,
  "make": g39,
  "markdown": g40,
  "markdown-nix": g41,
  "markdown-vue": g42,
  "mermaid": g43,
  "nix": g44,
  "objective-c": g45,
  "perl": g46,
  "php": g47,
  "postcss": g48,
  "powershell": g49,
  "prisma": g50,
  "proto": g51,
  "python": g52,
  "r": g53,
  "regexp": g54,
  "ruby": g55,
  "rust": g56,
  "scala": g57,
  "scss": g58,
  "shellscript": g59,
  "shellsession": g60,
  "solidity": g61,
  "sql": g62,
  "ssh-config": g63,
  "svelte": g64,
  "swift": g65,
  "systemd": g66,
  "terraform": g67,
  "toml": g68,
  "tsx": g69,
  "typescript": g70,
  "viml": g71,
  "vue": g72,
  "vue-directives": g73,
  "vue-interpolations": g74,
  "vue-sfc-style-variable-injection": g75,
  "xml": g76,
  "yaml": g77,
  "zig": g78,
}

// The grammars a language needs, its own last.
export const languages = {
  "astro": ["json","javascript","typescript","css","postcss","tsx","astro"],
  "awk": ["awk"],
  "bat": ["bat"],
  "c": ["c"],
  "cmake": ["cmake"],
  "cpp": ["regexp","c","cpp-macro","regexp","c","cpp"],
  "csharp": ["csharp"],
  "css": ["css"],
  "csv": ["csv"],
  "dart": ["dart"],
  "diff": ["diff"],
  "docker": ["docker"],
  "dotenv": ["dotenv"],
  "fish": ["fish"],
  "git-commit": ["diff","git-commit"],
  "git-rebase": ["shellscript","git-rebase"],
  "go": ["go"],
  "graphql": ["javascript","typescript","jsx","tsx","graphql"],
  "groovy": ["groovy"],
  "haskell": ["haskell"],
  "hcl": ["hcl"],
  "html": ["javascript","css","html"],
  "http": ["shellscript","json","java","xml","javascript","typescript","jsx","tsx","graphql","http"],
  "ini": ["ini"],
  "java": ["java"],
  "javascript": ["javascript"],
  "jinja": ["javascript","css","html","jinja-html","jinja"],
  "json": ["json"],
  "jsonc": ["jsonc"],
  "jsonl": ["jsonl"],
  "jsx": ["jsx"],
  "kotlin": ["kotlin"],
  "less": ["less"],
  "log": ["log"],
  "lua": ["c","lua"],
  "make": ["make"],
  "markdown": ["markdown"],
  "mermaid": ["mermaid"],
  "nix": ["markdown-nix","nix"],
  "objective-c": ["objective-c"],
  "perl": ["javascript","css","html","java","xml","css","javascript","sql","perl"],
  "php": ["javascript","css","html","java","xml","sql","javascript","json","css","php"],
  "powershell": ["powershell"],
  "prisma": ["prisma"],
  "proto": ["proto"],
  "python": ["python"],
  "r": ["r"],
  "regexp": ["regexp"],
  "ruby": ["javascript","css","html","javascript","css","haml","java","xml","sql","javascript","typescript","jsx","tsx","graphql","css","regexp","c","cpp-macro","regexp","c","cpp","c","javascript","shellscript","c","lua","yaml","ruby"],
  "rust": ["rust"],
  "scala": ["scala"],
  "scss": ["css","scss"],
  "shellscript": ["shellscript"],
  "shellsession": ["shellscript","shellsession"],
  "solidity": ["solidity"],
  "sql": ["sql"],
  "ssh-config": ["ssh-config"],
  "svelte": ["javascript","typescript","css","postcss","svelte"],
  "swift": ["swift"],
  "systemd": ["systemd"],
  "terraform": ["terraform"],
  "toml": ["toml"],
  "tsx": ["tsx"],
  "typescript": ["typescript"],
  "viml": ["viml"],
  "vue": ["css","javascript","typescript","json","javascript","css","html","javascript","css","html","html-derivative","markdown-vue","vue-directives","vue-interpolations","javascript","vue-sfc-style-variable-injection","vue"],
  "xml": ["java","xml"],
  "yaml": ["yaml"],
  "zig": ["zig"],
}

export const aliases = {
  "batch": "bat",
  "cmd": "bat",
  "c++": "cpp",
  "c#": "csharp",
  "cs": "csharp",
  "dockerfile": "docker",
  "gql": "graphql",
  "hs": "haskell",
  "properties": "ini",
  "js": "javascript",
  "cjs": "javascript",
  "mjs": "javascript",
  "kt": "kotlin",
  "kts": "kotlin",
  "makefile": "make",
  "md": "markdown",
  "mmd": "mermaid",
  "objc": "objective-c",
  "ps": "powershell",
  "ps1": "powershell",
  "pwsh": "powershell",
  "protobuf": "proto",
  "py": "python",
  "regex": "regexp",
  "rb": "ruby",
  "rs": "rust",
  "bash": "shellscript",
  "sh": "shellscript",
  "shell": "shellscript",
  "zsh": "shellscript",
  "console": "shellsession",
  "tf": "terraform",
  "tfvars": "terraform",
  "ts": "typescript",
  "cts": "typescript",
  "mts": "typescript",
  "vim": "viml",
  "vimscript": "viml",
  "yml": "yaml"
}
