# Ways of working

## Source workspace

- Edit source files directly in `/Volumes/MacData/Users/jmnovak/Projects/plexintel`, the user's open workspace on Aster (logical path `~/projects/plexintel`).
- Aster is the primary development host. Do not run resource-intensive development or builds on Birch. Local regression commands and fixture safeguards are documented in [Aster development](docs/aster-development.md).
- Do not put the primary implementation in a separate checkout or worktree under `/tmp` unless the user explicitly requests that arrangement. Keep changes visible in the user's workspace.
- `/tmp` is appropriate for source backups, isolated test data, and scratch execution directories.
- Clearly distinguish uncommitted changes, local commits, pushed branches, merges, and deployments when reporting status. A local commit does not make a change available on GitHub.

## Production

- Always publish to GitHub before deploying to Acorn. Verify the approved release commit is on GitHub's `main` branch using a fresh remote check, then deploy only the approved files from that exact commit. If publication or verification fails, stop before changing Acorn. GitHub publication and production deployment each require authorization.
- Acorn is the production application and predictive processing host. It is a Debian 13 x86-64 TrueNAS system container on Habanero at `192.168.1.199`. Work from `/opt/plexintel` for production operations. Habanero's persistent application storage at `/mnt/p2/ops/plexintel/prod` is bind-mounted at `/opt/plexintel` in Acorn.
- Production PostgreSQL remains on Birch. Production Ollama and embedding inference run on Habanero.
- Retain the former Birch application deployment for rollback only. Keep it inactive during normal production operations. Acorn is the sole production predictive runtime and scheduler owner. Preserve its current schedule during routine deployments.
- Use the existing [guarded backend restart procedure](docs/pipeline-log-recovery.md) on Acorn when an approved deployment needs a restart.

## Generated artifacts and private data

- Put temporary test logs, fixtures, reports, and scratch artifacts in a task-specific directory under `/tmp`, such as `/tmp/plexintel-<task>-<date>/`.
- Reserve `.secrets/` for credentials, persistent private runtime data, and private evidence or recovery backups that need retention. Do not use it as the default destination for routine test output, or copy temporary test logs there merely because it is ignored by Git.
- When retaining private evidence, explain its location and why it needs to persist. Keep sensitive temporary directories and files private, and keep private/generated data out of Git.
- Do not automatically move or delete existing `.secrets/` contents during cleanup; they may include required model artifacts, accounting records, recovery evidence, or backups.

These instructions record the user's working preferences. Follow the current task's scope and production boundaries; this file does not add routine approval checkpoints or override explicitly authorized work.
