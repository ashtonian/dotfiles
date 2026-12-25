# Writing documentation: READMEs, guides and reference pages

Documentation is thorough as a set and easy to move through page by page. Every fact a reader could need is written down once, in the place that reader looks, and is a link or two from the README. A page that holds everything is a page nobody can use: when a README or guide is hard to navigate, move material to its own page; never drop it.

## What gets documented

Every package and service documents eight topics. Each has one home, and most are not the README.

| Topic | Its home |
| --- | --- |
| Overview: what it is, who it is for, when to use something else | The README |
| Build, run and test | The README of a service; `CONTRIBUTING.md` for a library |
| API and interfaces | The language's own reference: godoc with runnable examples, TSDoc, an OpenAPI document |
| Configuration | One reference table |
| External dependencies | The README when the list is short, otherwise beside the configuration |
| Operations: health, metrics, failure modes | An operations page |
| Security | A security page, or a section of the operations page |
| Code map and design | A package's own files: the last section of its README, one line per file. How the packages fit together: an internals page |

- **A small package keeps all eight in its README**, under these headings, when they fit on a screen or two.
- **A package inside a larger repository shares the repository's pages.** Its README links to the sections that cover it.
- **An internal package needs no README** when its package comment says what it is.

## The README

The README is the front door. Someone who reads only its first screen knows what the thing is and whether it is for them, and can run the example. Someone looking for one fact finds the link to its page without reading the prose.

In this order:

1. **What it is and who it is for**, in a short paragraph. Say what it is not when a reader would otherwise assume it.
2. **Install and one runnable example**, taken from a test so it cannot rot.
3. **What it does:** the capabilities, a line each, each linking to the page that covers it.
4. **Where everything else is:** the topics that are not on this page, as links, and the documentation index.
5. **Status, compatibility, contributing and licence**, a line or a link each.

Reference tables, lists of exports, option tables, failure-mode catalogues and architecture detail go on their own pages. Nothing a newcomer has to scroll past sits between the first paragraph and the example. A package's code map may close its README: it is for the maintainer already in that directory, and it says where things are, not how they behave.

A package README inside a larger repository is shorter still: what the package is, when to use it instead of its siblings, one example, and links to its reference and to the guides that cover it.

## Pages

Each page serves one reader doing one thing.

| Kind | Reader | Shape |
| --- | --- | --- |
| Guide | Doing a task for the first time | The steps in the order they are done, with a runnable example. One task per page, titled by the task |
| Reference | Looking up a fact | Tables and uniform entries: options, configuration, operators, error codes, limits. Rendered from the code, or checked against it, wherever the repository can |
| Explanation | Wants to know why | Architecture, trade-offs, design notes. No instructions |
| Operations | On call at 2am | Symptom, check, action: "check X, if Y then Z." Health, metrics, failure modes, runbooks |
| Internals | Changing the code | Architecture and how the packages fit together, test layout, build, CI and release mechanics |

- **Split by purpose, not by length.** A long reference table is one page. A guide that covers six tasks is six guides. Split a page when it serves two kinds of reader, when a reader after one task has to pass the others, or when its headings no longer read as one subject.
- **Open with what the page covers and who it is for**, in one or two sentences, then what to read first, if anything.
- **`CONTRIBUTING.md` is the development loop:** set up, run the checks, what a change must pass, how it lands. How CI, releases and tooling work inside is internals, linked from it.

## Finding things

- **An index lists every page.** `docs/README.md` gives each page one line, grouped by kind, with the starting point first. Every README links to it, and every page is one link from it.
- **Headings name what a reader searches for:** the task, the option, the error message. Not "Notes", "Details", "Overview of X" or "More on X". Three levels at most.
- **Put the common case first.** Order sections by how often they are needed. The rare case, the caveat and the edge behaviour go below the path most readers take.
- **Link to the section that holds the fact**, with text that says where the link goes. Never "see here".
- **Name files for their content**, lower-case with hyphens, and keep anchors stable: other pages and other repositories link to them.

## One home per fact

- **State a fact once**, on the page whose reader needs it most. Everywhere else gets a link, or one line and a link when the caveat matters at the point of use.
- **Two statements of one fact drift.** When you find a copy, keep the one in the right home, delete the other and link.
- **Don't restate the code.** Signatures, export lists, defaults and enum values come from the language's reference or a table rendered from the code. Doc comments on exported identifiers are that reference, so they state the contract in full: what it does, what it returns, when it fails, concurrency and the zero value.
- **Config tables are the source of truth.** Every config value in code appears in the table with its type, default and description.

## Writing

- **Lead with what the reader does or gets.** The rule first, then the exception, then the reason only where it changes what the reader does.
- **Say it once.** No preamble, no closing summary, no "note that" or "it is worth mentioning". A sentence that repeats the table above it goes.
- **Show, then tell.** A runnable example first, then only the rules the example doesn't show.
- **One idea per sentence, one subject per paragraph.** Parallel facts are a list or a table. A table cell holds a value or a phrase; when it needs sentences, they go under the table.
- **Use the code's own names**, in code spans, and one term per concept throughout.
- **Describe what it does now**, in the present tense. Never how it used to work, and not what it doesn't do unless a reader would expect it to.
- **Cut what doesn't change what the reader does:** the history of the implementation, reasons nobody would question, qualifiers, and the same point made a second way. Never cut a fact a reader needs; move it to its home.
- **Length follows the subject, not a count.** A page is too long when its reader has to hunt, and too short when they have to guess.
- **Write only what you checked against the code.** The reader will act on it.

## Keeping it true

- **Examples run under test:** Go `Example` functions, doctests, or code the docs include from a test file. The README's example is one of them.
- **Tables are rendered from the code or checked against it** by a test: options, operators, error codes, configuration.
- **A docs check holds the rest in CI** where the repository has one: relative links and anchors, identifiers in code spans, examples. Move its targets when a page moves; never loosen it to make a page pass.
- **Docs change in the same PR as the code.**

## Before you finish

- The first screen of the README says what this is, and the example is the next thing on the page.
- Each of the eight topics is one link from the README.
- Every page is in the index and opens by saying what it covers.
- No fact is stated twice.
- No page serves two kinds of reader.
- Every example ran, and the docs check passes.

## A layout that works

```text
README.md               what it is, one example, the map
CONTRIBUTING.md         the development loop and what a change must pass
docs/
  README.md             the index
  guides/               one task per page
  reference/            options, configuration, errors: looked up, not read through
  operations.md         health, metrics, failure modes, runbooks
  security.md
  internals/            architecture, CI and release mechanics
<package>/README.md     what the package is, one example, links, its code map
```

A small repository needs less of it: a README and one or two pages. Use the folders once a kind has more than a few pages.
