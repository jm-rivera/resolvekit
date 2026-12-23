@AGENTS.md
@CONTRIBUTING.md

# Claude Code

- Git ignores `.claude/` and `CLAUDE.local.md`. Keep personal settings there and shared instructions in `AGENTS.md` or `CONTRIBUTING.md`.
- When several agents share a working tree, assign files to each one. Do not let them run `git stash`, `checkout`, `reset` or `clean`.
- Give at least one reviewer only the diff and the acceptance criteria, without the design reasoning.
