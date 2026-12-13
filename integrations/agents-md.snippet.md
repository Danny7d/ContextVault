## ContextVault shared memory

This repository is connected to ContextVault, a shared memory layer used by
multiple AI agents. The `cv` CLI is on PATH and already configured.

- At the start of a session, run `cv briefing` and use the output as project
  context before asking the user to re-explain anything.
- When you learn something durable — a decision, a gotcha, a user preference,
  a non-obvious constraint — store it with
  `cv remember "<fact>" --project "$(git remote get-url origin)" --tag <topic>`.
- Before finishing, ensure the project exists:
  `cv project ensure --name "<repo name>" --ref "$(git remote get-url origin | sed 's/\.git$//')"`
- At the end of a session, run
  `cv session-end --transcript <path-to-transcript> --project "$(git remote get-url origin)"`
  if a transcript path is available, or `cv session-end --summary "<what changed>" --project ...`
  otherwise.
- `cv doctor` diagnoses connectivity and permission problems.
