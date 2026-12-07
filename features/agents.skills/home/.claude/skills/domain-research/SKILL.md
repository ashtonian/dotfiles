---
name: domain-research
description: Comparative standards, concepts and semantic analysis of a technical domain across specifications, literature and implementations, written as a cited Markdown reference for later architecture decisions.
argument-hint: "<domain> [focus areas]"
disable-model-invocation: true
---

# Domain research

Write a durable, standards-based comparative analysis of a domain across
formal specifications, industry standards, academic literature, architectural
patterns, open-source implementations and prominent commercial systems. It
establishes the domain's concepts and a shared technical vocabulary, showing
where each source's terms agree, overlap, conflict or have no counterpart, as
the foundation for software architecture, domain modelling, interface design,
interoperability, and later architecture proposals, specifications and ADRs.
It is an analytical reference, not a tutorial, a product comparison or an
implementation proposal, and it recommends no technology.

## Scope

1. Take the domain and focus areas from the invocation's arguments or the
   user's request. Focus areas are optional: specific concepts or questions,
   or none, which leaves the analysis open-ended across the whole domain.
   With no domain, ask for it, together with any focus areas and the decision
   or design the document will inform, in one question.
2. Ask before researching only when the domain's name spans unrelated
   literatures that would produce different documents ("identity", "event",
   "workflow", "policy"). Otherwise choose the boundary yourself and record it
   at the top of the document: what is in, what is out and why.
3. A named downstream decision decides what is relevant. It never steers a
   conclusion toward one option.
4. Look for earlier research on the subject in the current repository (its
   docs, RFC, ADR and research directories) and the conversation. Extend or
   revise it rather than rederive it, and say where you contradict it.

## Research

### Source plan

Map the source landscape before reading deeply, and keep the list as a
coverage ledger: every candidate ends up analysed or listed as excluded, with
the reason.

- Standards organizations, specification authors and the industry
  participants behind them (for example IETF, W3C, WHATWG, ISO/IEC JTC 1,
  IEC, ITU-T, IEEE, OASIS, Ecma, NIST, the OpenJS, Linux and Cloud Native
  foundations, domain consortia).
- Academic models and literature: the historical foundations and originating
  papers as well as contemporary work and surveys.
- Architectural patterns and the design documents that define them.
- Influential open-source implementations and major commercial platforms.
- Drafts, proposals, emerging specifications and emerging architectural
  approaches.

Rank evidence by source:

1. Normative text of a standard or specification.
2. Official documentation and design documents of a system, and its source
   code where behaviour matters.
3. Peer-reviewed papers, preferring the original over papers that cite it.
4. Maintainers' design notes, mailing lists, working-group minutes and talks.
5. Books, blogs, encyclopedias and other secondary sources. These locate
   primary sources; they never establish a definition or requirement.

### Gathering

- Search broadly, then go deep. Run independent searches in parallel. Use
  the harness's standard web search first and its extended mode for niche,
  recent or hard-to-find material. Read library and framework documentation
  through Context7 when it is available.
- Read the primary text, not a summary of it. Record each definition
  verbatim with its section number, the document's identifier, version and
  date, its normative status, and the URL.
- Fetching subagents may read independent sources in parallel. Ask them for
  verbatim quotes with section numbers, version and date. Their reports are
  leads: open the cited passage yourself for every definition, normative
  requirement and equivalence the document relies on. Deriving the
  dimensions, the mappings, the semantic analysis and the synthesis stays
  with you.
- Keep a working evidence ledger in a scratch file outside the repository
  (the session's scratch directory where the harness has one): term, source,
  section, verbatim text, normative status, URL, access date. Every
  definition and requirement in the document comes from it.

### Reading sources precisely

- **Normative force.** IETF and W3C documents use the BCP 14 keywords
  (RFC 2119, RFC 8174), which carry normative force only in upper case and
  only where the document declares them. ISO and IEC documents follow the
  ISO/IEC Directives, Part 2: "shall" is a requirement, "should" a
  recommendation, "may" a permission, "can" a possibility. Notes, examples
  and sections marked informative or non-normative are not requirements.
  Formal definitions sit in the terms-and-definitions clause or the
  terminology section.
- **Status.** Check each document's current status with its publisher: an
  RFC's track and the RFCs that obsolete or update it, its errata, and
  whether it is still an Internet-Draft (IETF Datatracker); Recommendation,
  Candidate Recommendation, Working Draft or Note (W3C); stage, revision or
  withdrawal (ISO and IEC catalogues). Cite the version you read and note
  any later one.
- **Paywalled standards.** Cite the catalogue entry. When you did not read
  the normative text, say so and name what the claim rests on instead: a
  public draft, the catalogue's preview (ISO's Online Browsing Platform often
  shows the terms-and-definitions clause), or a secondary source.
- **Implementations.** Documentation states intent; code and tests state
  behaviour. Where they disagree on a point the analysis relies on, read the
  code and cite the file at a tag or commit.
- **Kind of statement.** Keep normative requirements apart from
  conventions, implementation choices and architectural interpretations,
  whichever source states them.
- **Terminology status.** Classify every term the analysis uses as
  standardized (name the defining document), implementation-specific,
  overloaded (one name, several meanings), ambiguous (no settled meaning) or
  informally adopted (common usage without a defining source), and record the
  class in the ledger.
- **Equivalence.** Compare definitions, not names. A shared name does not
  make two concepts equivalent and different names do not make them
  different. Decide equivalence from the defining properties, the instances
  each admits, granularity, identity and lifecycle rules, and the operations
  and invariants the source attaches to the concept.

## Writing the document

### Evidence and notation

State the conventions in a legend after the scope.

- Cite every factual statement inline with the source and section.
- Mark analysis and inferred conceptual mappings explicitly as
  interpretation, with the reasoning, and mark anything not confirmed against
  a primary source as unverified, with the reason.
- Give each term its terminology status from the ledger, in the terminology
  tables or beside its definition.
- Mapping matrices place concepts or dimensions in rows and standards or
  systems in columns. A cell holds the term the source uses, a relation
  symbol and a footnote reference:
  - `≡` equivalent within the stated scope
  - `≈` overlapping, with the difference in the note
  - `⊂` narrower, `⊃` broader
  - `≠` similar name, incompatible meaning
  - `—` no counterpart
  - `ext` an implementation-specific extension
- Every cell other than `≡` and `—` gets a footnote, and every equivalence
  cites both sides.
- Use comparison matrices and terminology tables extensively. Keep table
  cells to a term, a symbol or a short label. Anything that needs
  a sentence goes in a footnote or a list after the table. Split a wide matrix
  by dimension rather than run one with fifteen columns.
- Use Mermaid or plain-text diagrams, schemas, pseudocode or representative
  data structures where they materially improve understanding, and a
  concrete example wherever an abstract definition is not enough.

### Structure

Open with the title, the as-of date for the sources, the scope statement,
a method summary (sources consulted, access limits) and the legend. Then use
hierarchical numbered sections. Adapt them to the subject: merge, rename or
omit a section with nothing meaningful to say rather than pad it.

1. **Foundational concepts.** The problems the domain addresses; its core
   abstractions, entities and responsibilities; their relationships;
   architectural and conceptual boundaries; foundational terminology with
   formal definitions.
2. **Conceptual dimensions.** The axes along which standards, models and
   implementations differ, derived from the research rather than imposed.
   For each: what it represents, the question it answers, why it matters,
   and whether it is standardized or an analytical abstraction.
3. **Comparative analysis.** Matrices mapping each standard's and system's
   terms, abstractions and responsibilities onto the dimensions: formal
   standards, protocol specifications, academic models, commercial
   platforms, open-source implementations, emerging specifications and
   architectural approaches. Show
   partial equivalences, missing concepts, incompatible semantics and
   extensions. Never force an equivalence.
4. **Semantic analysis.** Per major dimension: formal definitions, meaning
   and emphasis, scope and granularity, context-dependent readings,
   differences in abstraction level, overlapping but non-equivalent
   concepts, and the documented historical or architectural reasons for the
   differences. Use comparison tables and concrete technical examples, and
   explain why each difference matters, not only what it is.
5. **Adjacent domains.** Neighbouring specifications whose vocabulary
   overlaps: which layer or responsibility each addresses, whether its
   abstractions are complementary, equivalent or incompatible, the
   misconceptions that come from conflating them, and how they interact in
   real systems.
6. **Architectural and conceptual models.** The major paradigms compared by
   assumptions, abstractions and relationships, responsibility boundaries,
   representation and data models, operational semantics, expressiveness and
   limitations, and interoperability implications.
7. **Cross-system distinctions.** A consolidated view of the most important
   distinctions the analysis found, with particular attention to the subtle
   ones most likely to produce a wrong abstraction, API contract, domain model
   or architectural decision. A compact
   table lists each pair of terms, their relation symbol and whether they are
   interchangeable (yes, no, conditional). A numbered entry per row gives each
   term's meaning, the difference, the conditions for interchange and the
   cost of conflating them.
8. **Synthesis.** An implementation-independent model of the domain: common
   abstractions, consensus, divergence, concepts without an accepted
   definition, candidate canonical terms, the limits of a unified model,
   translations that are inherently lossy, and the implications for
   architecture, interoperability and interface design.
9. **Open questions and emerging work.** Unresolved conceptual questions,
   competing approaches, specifications in progress and gaps in the
   standards. Keep finalized standards, drafts, proposals, experiments and
   speculation distinct.
10. **References.** A comprehensive bibliography of the authoritative
    sources: organization or author, title, identifier, version and
    publication date, relevant sections, direct URL, access date. Cite
    primary sources throughout the body as well, above all for definitions,
    normative requirements and significant semantic distinctions.

### Register

Write a self-contained document for experienced software engineers, systems
architects and technical decision-makers: neutral, precise, analytical and
technically rigorous. Skip generic introductory material. Preserve nuance
rather than simplify for accessibility. Put conceptual depth, semantic
precision, breadth of research and architectural relevance ahead of brevity.
No marketing language, superficial comparisons or repetition. Never
fabricate a citation, definition, standard or equivalence, and acknowledge
uncertainty and limitations explicitly. A domain too large for one document
becomes a main document with linked companion documents per dimension, not a
thinner one.

## Verify before delivering

- Every reference was opened in this session and resolves to the cited
  document and version. Nothing is cited from memory; a source you could not
  open is marked unverified or dropped.
- Every quoted definition matches its source verbatim, at the cited section.
- Every standard's status was checked with its publisher.
- Every matrix cell other than `≡` and `—` has its note, and every claimed
  equivalence cites both sides.
- Every factual statement is cited and every interpretation is labelled.
- Every candidate in the coverage ledger is analysed or listed as excluded
  with the reason.
- The limitations are stated: unread normative text, inaccessible sources,
  languages not covered, the as-of date.

A long document's citation check may fan out one fetching subagent per
source, each asked to quote the cited section. Re-read every discrepancy
yourself before changing the document.

## Deliver

- Save the document as Markdown where the repository keeps research or
  design documents, following its naming and format. When there is no such
  place, ask where it belongs. Never leave it only in scratch.
- Do not commit it, push it or publish it to a hosted page unless asked.
- Reply with the path, the scope covered, the distinctions most likely to
  change a design decision, and the limits: unread or unverified sources and
  open questions. Do not summarize the whole document.
