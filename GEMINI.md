# GEMINI.md

Repository-specific Antigravity instructions and conventions for `agentic-ai`.

## Making Changes in This Repository

### Repository Rulesets (`main`)

The `main` branch is protected by an active GitHub ruleset (**Protect main branch**):

- **Pull Requests required:** Direct pushes to `main` are blocked. Every change must be merged through a Pull Request (`merge`, `squash`, or `rebase`).
- **Signed commits required:** All commits targeting `main` must be cryptographically signed (`required_signatures`). Never pass `--no-gpg-sign` or disable commit signing.
- **No force pushes or deletion:** Non-fast-forward pushes (`git push --force`) and deleting `main` are blocked.

### Required Git & Pull Request Workflow

Whenever making changes to this repository:

1. **Sync with `origin/main` first:**
   ```bash
   git fetch origin --prune
   ```
2. **Create a new branch from `origin/main`** (never commit directly to `main`):
   ```bash
   git checkout -b <type>/<short-description> --no-track origin/main
   ```
   Use descriptive branch prefixes such as `feat/`, `fix/`, `docs/`, or `chore/`.
3. **Make focused, signed commits** following [Conventional Commits](https://www.conventionalcommits.org/) (e.g., `feat(scripts): ...`, `docs: ...`, `chore(notes): ...`).
4. **Push the branch to `origin`:**
   ```bash
   git push -u origin <branch-name>
   ```
5. **Open a Pull Request targeting `main`:**
   ```bash
   gh pr create --base main --head <branch-name> --title "<title>" --body "<summary>"
   ```
   Do not merge PRs automatically unless explicitly asked by the user.

---

## Extracting Notes from Bear

Bear is the source of truth for learning notes backed up under `notes/`. Use [`scripts/export_bear_notes.py`](scripts/export_bear_notes.py) (stdlib-only Python 3.12+; see [`scripts/README.md`](scripts/README.md) for the full CLI reference) rather than exporting manually.

### Standard Workflow

```bash
# 1. Preview planned writes/updates/deletions without modifying disk
uv run python scripts/export_bear_notes.py --dry-run -v

# 2. Export #Coding/Agentic AI notes and attachments into notes/
uv run python scripts/export_bear_notes.py

# 3. Export and remove stale notes/assets no longer matching in Bear (keeps .gitkeep)
uv run python scripts/export_bear_notes.py --prune
```

To target a different Bear tag or output directory:

```bash
uv run python scripts/export_bear_notes.py --tag "Coding/APIs" --output /tmp/apis
```

### Key Export Rules & Behavior

- **Read-only Bear access:** The script snapshots Bear's `database.sqlite` (along with `-wal`/`-shm` sidecars) into a temporary directory before querying. Never write directly to Bear's live SQLite database.
- **Tag-to-folder mirroring:** Notes under `#Coding/Agentic AI` mirror their deepest subtag into kebab-case subdirectories under `notes/` (e.g., `#Coding/Agentic AI` → `notes/`, `#Coding/Agentic AI/Phase 0` → `notes/phase-0/`, `#Coding/Agentic AI/General` → `notes/general/`, `#Coding/Agentic AI/Projects` → `notes/projects/`).
- **Attachments & internal links:** Referenced images/files are copied to `notes/assets/<note-slug>/` with rewritten relative paths; internal Bear links (`bear://x-callback-url/open-note?...`, `[[Note Title]]`, `[[Note Title/Heading|Alias]]`, `[[/Heading|Alias]]`) are rewritten to relative `.md` links and `#heading` anchors outside code blocks.
- **macOS Full Disk Access:** Reading `~/Library/Group Containers/9K33E3U3T4.net.shinyfrog.bear/Application Data/` requires Full Disk Access for the terminal app (or passing a readable database copy via `--db-path`).
- **Syncing via PR:** Always run Bear note exports on a new branch (e.g., `chore/sync-bear-notes`), commit the updated Markdown/assets, push, and open a Pull Request into `main`.
