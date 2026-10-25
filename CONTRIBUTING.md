# Contributing to Endarr

## Commit messages

We follow the seven rules from
[How to Write a Git Commit Message](https://cbea.ms/git-commit/) (Chris Beams).
In short:

1. **Separate subject from body with a blank line.**
2. **Limit the subject line to 50 characters.** Hard limit 72 if unavoidable.
3. **Capitalize the subject line.**
4. **Do not end the subject line with a period.**
5. **Use the imperative mood** in the subject line — it must complete
   "If applied, this commit will …" correctly
   (e.g. "Add webhook idempotency", not "Added" or "Adds").
6. **Wrap the body at 72 characters.**
7. **Use the body to explain what and why vs. how** — the diff already shows
   how; the body gives context a reviewer can't reconstruct.

### Enforced mechanically

`scripts/commit.py [--dry-run] <paths>...` (message on stdin) validates the
mechanically checkable rules above **before anything touches git** —
rules 1, 3, 4, and 6 hard; rule 2 hard at 72, warning at 51. Rules 5 and 7
are human judgments and appear as reminders. It then performs the safe
motion: explicit `git add`, `git commit -F`, a non-empty verification, and
the short hash for citing.

The same check runs on every `git commit` through the `commit-msg` hook.

Rule 3 is enforced from 2026-10-25 onward; earlier lowercase subjects in the
history are left as-is.

### Example

```
Summarize changes in around 50 characters or less

More detailed explanatory text, if necessary. Wrap it to about 72
characters or so. In some contexts, the first line is treated as the
subject of the commit and the rest of the text as the body. The
blank line separating the summary from the body is critical.
```

### Tips from the article, worth keeping

- The subject line is a title, not a sentence — don't capitalize every word.
- If it feels impossible to summarize in 50 characters, the commit is probably
  doing several things; consider splitting it.
- Bodies may use Markdown where the tooling renders it.
- Reference issues and PRs in the body, not the subject.

## Workflow

- One logical change per commit; keep the build green at every commit when
  possible.
- History on `main` should read as a narrative of the project:
  `git log --oneline` should tell the story.
