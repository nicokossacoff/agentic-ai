# Scripts

Repository utilities for maintaining and syncing project content.

## `export_bear_notes.py`

Exports Markdown notes and attachments from Bear's local macOS SQLite database into the repository's `notes/` directory. Uses only the Python 3.12 standard library (no extra dependencies).

### What It Does

- **Safe read-only Bear snapshot:** Copies Bear's `database.sqlite` along with any `-wal` and `-shm` sidecar files into a temporary directory before querying, so Bear's live database is never locked or modified. Dynamically discovers Core Data's `Z_<N>TAGS` note-tag junction table (ignoring `Z_<N>PINNEDINTAGS`) and optional columns (`ZENCRYPTED`, `ZPERMANENTLYDELETED`, `ZARCHIVED`).
- **Subtag-to-folder mirroring:** Defaults to `#Coding/Agentic AI` and mirrors nested Bear subtags as kebab-case subdirectories under `notes/`:
  - `#Coding/Agentic AI` → `notes/`
  - `#Coding/Agentic AI/General` → `notes/general/`
  - `#Coding/Agentic AI/Projects` → `notes/projects/`
  - `#Coding/Agentic AI/Phase 0` → `notes/phase-0/`
- **Attachment extraction & path rewriting:** Locates referenced images and files in Bear's `Local Files/Note Images/` and `Local Files/Note Files/`, copies changed files into `notes/assets/<note-slug>/`, and rewrites Markdown links to relative paths.
- **Internal Bear link rewriting:** Converts `bear://x-callback-url/open-note?id=...&header=...`, `[[Note Title]]`, `[[Note Title/Heading|Alias]]`, and same-note `[[/Heading|Alias]]` links into relative `.md` links and GitHub-style `#heading` anchors. Fenced code blocks, inline code spans, and links to notes outside the exported set are left untouched.
- **Idempotent sync & opt-in pruning:** Writes notes and copies assets only when contents change. Pass `--prune` to remove stale exported `.md` files and unused assets while preserving `.gitkeep` and pre-existing empty phase folders.

### Usage

```bash
# Preview planned exports without modifying disk
uv run python scripts/export_bear_notes.py --dry-run -v

# Export #Coding/Agentic AI notes into notes/
uv run python scripts/export_bear_notes.py

# Export and remove stale notes/assets no longer matching in Bear
uv run python scripts/export_bear_notes.py --prune

# Export a different tag to a custom directory
uv run python scripts/export_bear_notes.py --tag "Coding/APIs" --output /tmp/apis

# Export all non-trashed Bear notes regardless of tag
uv run python scripts/export_bear_notes.py --all-notes --output /tmp/all-bear-notes
```

### CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--tag TAG` | `Coding/Agentic AI` | Bear tag to export, including nested subtags (mutually exclusive with `--all-notes`). |
| `--all-notes` | `false` | Export all non-trashed Bear notes regardless of tag. |
| `--output PATH` | `notes/` | Destination root directory for exported Markdown files and `assets/`. |
| `--db-path PATH` | `~/Library/Group Containers/9K33E3U3T4.net.shinyfrog.bear/Application Data/database.sqlite` | Path to Bear's SQLite database. |
| `--include-archived` | `false` | Include archived Bear notes (excluded by default). |
| `--prune` | `false` | Delete previously exported `.md` files and unused assets under `--output` that are no longer in the export set (keeps `.gitkeep`). |
| `--dry-run` | `false` | Preview planned file writes and deletions without modifying disk. |
| `-v`, `--verbose` | `false` | Print unchanged files, multi-subtag notices, skipped locked notes, and unresolved external links. |

### macOS Permissions

If your terminal fails with a `PermissionError` when accessing Bear's container directory (`~/Library/Group Containers/9K33E3U3T4.net.shinyfrog.bear/...`), grant **Full Disk Access** to your terminal app in:

> **System Settings → Privacy & Security → Full Disk Access**

Alternatively, pass a readable copy of the database via `--db-path`.
