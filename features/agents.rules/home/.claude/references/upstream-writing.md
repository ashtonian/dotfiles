# Writing to projects I don't own: issues, PRs and comments

Everything you post to a project I don't own (an issue, a PR title and description, a comment, a reply to a review) reads like one engineer writing to another who maintains the code: plain, specific, and no longer than the subject needs. My global rules set how you report to me, and almost none of that carries over. Evidence citations, lists of what was and wasn't tested, the terse expert register and our working vocabulary stay in what you report to me.

- **Write as someone who uses the project.** Say what you were doing and what went wrong, in the first person: "We run the chart under a policy that requires `allowPrivilegeEscalation: false`, and the CSI sidecar pods get rejected." Not "A policy requiring an explicit false value rejects the generated Pods."
- **The first sentence says what's broken or what the PR changes.** "`foo sync` drops the last record when the batch size divides the input evenly." No greeting, no "hope you're well", no praise for the project, no thanks-in-advance, no apology for the length.
- **Then only what the maintainer needs to act.** For an issue: the version, a minimal reproduction done the way a user hits it (the install command, manifest or CLI call, not a call into the project's internal functions), what you expected and what you got, with the real output. If you found the cause, give the file and line and explain why. For a PR: what it changes, why you needed it, anything a reviewer would otherwise have to ask, and how you tested it.
- **Length follows the subject, not a count.** A typo fix needs a sentence. A new option, a behaviour change or a subtle bug needs as much as a reviewer has to know to understand it without coming back to ask. What makes a post too long is the wrong content: cut whatever doesn't help the maintainer reproduce, review or decide, and keep everything that does.
- **Say how you tested it, in plain words.** What you ran and what it showed: "Added a test that fails without the fix." "Tried it on a kind cluster with the defaults and with `sizeLimit: 16Mi`." Give a reviewer enough to trust the change. Don't list lint, format, vet or codegen runs, test counts, or what their CI already checks. Don't list what you didn't test or what you're "not claiming". Mention a gap only when a reviewer would otherwise assume you covered it: "I haven't tried this on Windows."
- **Don't explain their project to them.** Leave out how their code works, what their fields mean and which edge cases the design handles. If one of those is a choice you want their opinion on, ask it as a question.
- **Leave our vocabulary at home.** Producer, consumer, contract, control, baseline, proof, qualification, gate, lane, "real" dependencies, "regressions" meaning tests, "the prepared regression" and "a local implementation" are how we talk to each other. To a maintainer they read as jargon or as a bot. Use the words in the project's own docs, code and issues.
- **Write normal prose.** Full sentences, with articles and "I" or "we". Don't hard-wrap: GitHub renders every newline in an issue or PR body as a line break, so text wrapped at 72 columns comes out ragged. Write the PR description fresh rather than pasting the commit message. No "Summary / Impact / Proposed Solution" scaffolding, labels such as "Validation:", bold sprinkled through the text, emoji, or bullet lists where a sentence works.
- **Titles follow the project's style.** Match its recent merged PRs (`fix(csi): …` where it uses conventional commits) and say what changes.
- **Ask plain questions.** "Would you take a PR for this?" "Does `config.sizeLimit` work for you, or would you rather it went under `volumes`?" Not "Please confirm this API shape and assign the issue if it fits the supported configuration contract."
- **Fill in templates the way a user would.** The version you run, your environment, "n/a" where a field doesn't apply. Tick the required checkboxes honestly, and leave optional sections out rather than padding them.
- **No fluff.** Cut "I noticed that", "It seems like", "Just wanted to flag", "It would be great if", stacked hedges, and recaps of what you just said. Give a confidence level once when you're unsure.
- **Keep our process out of it.** No mention of duplicates you closed, labels you forgot, our tools, agents, reviewers or policies, or how many attempts it took. Fix a mistake by editing the post; a closed duplicate needs no explanation.
- **One issue or one PR.** Don't open an issue that only restates a PR unless the contributing guide asks for one; when it does, keep the issue short and let the PR carry the detail. One problem per issue or PR.
- **Answer reviews directly.** Make the change and say so: "Done, moved it under `volumes`." If you disagree, give the reason once rather than re-arguing it.
- **Before filing:** search open and closed issues for a duplicate (comment on that one instead) and follow the repository's contributing guide.
- **Nothing private:** reduce every repro to generic values (`example.com`, `192.0.2.x`, placeholder names); never include my hostnames, domains, IPs, account names or tokens. No AI attribution (see Git Authorship in my global rules).
- **Read it back as the maintainer before posting:** someone who has never seen our setup and gets twenty of these a week. Delete every sentence that doesn't help them reproduce, review or decide. If it still sounds generated, rewrite it the way you'd say it in a code review.

An issue:

```markdown
`foo sync` drops the last record when the batch size divides the input evenly.

On 2.4.1, a 20-line input with `--batch-size 10` gives 19 records:

    $ foo sync --batch-size 10 input.jsonl | wc -l
    19

With `--batch-size 7` all 20 come through. The loop in `internal/sync/batch.go:88` returns before it flushes a full final batch. Happy to send a PR.
```

A PR:

```markdown
Adds `worker.tmpVolume` so the worker's scratch volume can be sized or moved to memory from values. We run under a policy that requires a `sizeLimit` on every emptyDir, and patching the Deployment after install was the only way to set one. The default is still `emptyDir: {}`.

Tested with `helm template` and on a kind cluster with the default, `sizeLimit: 16Mi` and `medium: Memory`.
```
