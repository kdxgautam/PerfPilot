# Local repositories

Clone or copy Python repositories here, one per directory:

```sh
git clone https://github.com/<owner>/<project>.git repositories/<project>
```

Studio discovers direct children of this directory when you click **Refresh repositories**.
It reads files and runs `git rev-parse`, `git status` and `git archive` with system and global
Git configuration disabled. It never imports or runs repository code, and it never changes
these files. Preparation needs a clean working tree at a committed revision.

Everything here except this file is ignored by Git. Preparation files that Studio saves live in
`repository_configs/<id>/`, which is also ignored.

Studio refuses symlinked entries, names outside `[A-Za-z0-9._-]`, Git worktrees and
repositories whose `.git/config` contains settings that can run commands (filters,
fsmonitor, hooks, includes and similar).
