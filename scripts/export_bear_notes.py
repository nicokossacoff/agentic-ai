#!/usr/bin/env python3
"""Export Markdown notes and attachments from Bear's local macOS SQLite database.

Reads a temporary snapshot of Bear's Core Data SQLite database (including WAL
files) so Bear's live database is never locked or modified.

Default behavior for this repository:
  - Filters Bear notes tagged `#Coding/Agentic AI` (including nested subtags)
  - Mirrors subtags into kebab-case subdirectories under `notes/`
    (e.g. `#Coding/Agentic AI/Phase 0` -> `notes/phase-0/`,
          `#Coding/Agentic AI/General` -> `notes/general/`,
          root `#Coding/Agentic AI`    -> `notes/`)
  - Copies referenced images/files into `notes/assets/<note-slug>/` and rewrites
    Markdown links to relative paths
  - Rewrites internal Bear links (`bear://x-callback-url/open-note?...` and
    `[[Note Title]]` / `[[/Heading]]`) to relative Markdown links
  - Overwrites changed files idempotently, with an opt-in `--prune` flag to
    remove stale exported notes and unused assets

Usage:
    uv run python scripts/export_bear_notes.py
    uv run python scripts/export_bear_notes.py --dry-run -v
    uv run python scripts/export_bear_notes.py --prune
    uv run python scripts/export_bear_notes.py --tag "Coding/APIs" --output /tmp/apis
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT_BEAR_DATA_DIR = (
    Path.home()
    / "Library"
    / "Group Containers"
    / "9K33E3U3T4.net.shinyfrog.bear"
    / "Application Data"
)
DEFAULT_DB_PATH = DEFAULT_BEAR_DATA_DIR / "database.sqlite"
DEFAULT_TAG = "Coding/Agentic AI"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = REPO_ROOT / "notes"

# Regex patterns for Markdown parsing and link rewriting.
FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"(`+)([^\n]*?)\1")
MD_LINK_OR_IMAGE_RE = re.compile(r"(!?\[[^\]]*\])\(([^)\n]+)\)")
BEAR_URL_LINK_RE = re.compile(
    r"\[([^\]]+)\]\((bear://x-callback-url/open-note\?[^)\s]+)\)"
)
WIKI_LINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")
BEAR1_ASSET_RE = re.compile(r"\[(image|file):([^\]\n]+)\]")
UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")
UNESCAPED_SLASH_RE = re.compile(r"(?<!\\)/")
LINK_TITLE_RE = re.compile(r'^(.*?)\s+("[^"]*"|\'[^\']*\')$')


@dataclass(frozen=True)
class BearAttachment:
    uuid: str
    filename: str
    source_path: Path | None


@dataclass(frozen=True)
class BearNote:
    pk: int
    uuid: str
    title: str
    text: str
    tags: tuple[str, ...]
    attachments: tuple[BearAttachment, ...]


@dataclass(frozen=True)
class PlannedExport:
    note: BearNote
    dest_path: Path
    note_slug: str
    subtag: str | None


@dataclass
class ExportStats:
    notes_created: int = 0
    notes_updated: int = 0
    notes_unchanged: int = 0
    notes_pruned: int = 0
    assets_copied: int = 0
    assets_unchanged: int = 0
    assets_pruned: int = 0
    skipped_locked: int = 0
    missing_assets: int = 0
    unresolved_links: int = 0


def normalize_tag(tag: str) -> str:
    """Strip surrounding `#`, whitespace, and `/` from a Bear tag."""
    return tag.strip().strip("#").strip().strip("/")


def slugify_segment(text: str) -> str:
    """Convert text into a clean ASCII kebab-case path segment."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    return slug or "untitled"


def sanitize_asset_filename(filename: str) -> str:
    """Sanitize an attachment filename into a URL-safe kebab-case name with extension."""
    path = Path(filename)
    stem_slug = slugify_segment(path.stem)
    suffix = "".join(
        re.sub(r"[^a-z0-9.]", "", ext.lower()) for ext in path.suffixes if ext
    )
    return f"{stem_slug}{suffix}"


def github_heading_slug(heading: str) -> str:
    """Generate a GitHub Flavored Markdown heading anchor slug."""
    cleaned = heading.strip().lower()
    cleaned = re.sub(r"[^\w\s-]", "", cleaned)
    return cleaned.replace(" ", "-")


def relative_posix(from_dir: Path, to_path: Path) -> str:
    """Return a POSIX-style relative path from `from_dir` to `to_path`."""
    return PurePosixPath(os.path.relpath(to_path, from_dir)).as_posix()


@contextmanager
def open_bear_db_snapshot(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Copy Bear's SQLite database (+ WAL/SHM) to a temp dir and open it safely."""
    if not db_path.exists():
        raise FileNotFoundError(f"Bear database not found at: {db_path}")

    with tempfile.TemporaryDirectory(prefix="bear_export_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        tmp_db = tmp_dir / db_path.name
        shutil.copy2(db_path, tmp_db)

        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                shutil.copy2(sidecar, tmp_dir / sidecar.name)

        conn = sqlite3.connect(tmp_db)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()


def get_table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Return the set of column names for a SQLite table."""
    rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
    return {str(row["name"]) for row in rows}


def discover_note_tag_junction(conn: sqlite3.Connection) -> tuple[str, str, str]:
    """Dynamically locate Bear's Core Data note-to-tag junction table and FK columns."""
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name ASC"
    ).fetchall()

    for row in tables:
        table_name = str(row["name"])
        if not re.fullmatch(r"Z_\d+TAGS", table_name):
            continue
        columns = get_table_columns(conn, table_name)
        note_cols = [c for c in columns if re.fullmatch(r"Z_\d+NOTES", c)]
        tag_cols = [c for c in columns if re.fullmatch(r"Z_\d+TAGS", c)]
        if len(note_cols) == 1 and len(tag_cols) == 1:
            return table_name, note_cols[0], tag_cols[0]

    raise RuntimeError(
        "Could not locate Bear's note-tag junction table (Z_<N>TAGS) in SQLite schema."
    )


def find_attachment_on_disk(
    local_files_dir: Path, asset_uuid: str, filename: str
) -> Path | None:
    """Locate an attachment inside Bear's `Local Files/Note Images` or `Note Files`."""
    if not local_files_dir.exists():
        return None

    for subdir in ("Note Images", "Note Files"):
        asset_dir = local_files_dir / subdir / asset_uuid
        if not asset_dir.is_dir():
            continue

        direct = asset_dir / filename
        if direct.is_file():
            return direct

        # Fallback for macOS NFC/NFD Unicode filename normalization differences.
        target_nfc = unicodedata.normalize("NFC", filename)
        for candidate in asset_dir.iterdir():
            if candidate.is_file() and (
                unicodedata.normalize("NFC", candidate.name) == target_nfc
            ):
                return candidate

    return None


def load_bear_notes(
    conn: sqlite3.Connection,
    local_files_dir: Path,
    root_tag: str | None,
    include_archived: bool,
    stats: ExportStats,
    verbose: bool = False,
) -> list[BearNote]:
    """Load matching Bear notes, their tags, and their attachments from SQLite."""
    note_cols = get_table_columns(conn, "ZSFNOTE")
    required = {"Z_PK", "ZUNIQUEIDENTIFIER", "ZTITLE", "ZTEXT"}
    missing = required - note_cols
    if missing:
        raise RuntimeError(
            f"Unexpected Bear ZSFNOTE schema; missing columns: {sorted(missing)}"
        )

    where_clauses: list[str] = []
    if "ZTRASHED" in note_cols:
        where_clauses.append("COALESCE(ZTRASHED, 0) = 0")
    if "ZPERMANENTLYDELETED" in note_cols:
        where_clauses.append("COALESCE(ZPERMANENTLYDELETED, 0) = 0")
    if not include_archived and "ZARCHIVED" in note_cols:
        where_clauses.append("COALESCE(ZARCHIVED, 0) = 0")

    encrypted_select = (
        "COALESCE(ZENCRYPTED, 0) AS encrypted"
        if "ZENCRYPTED" in note_cols
        else "0 AS encrypted"
    )
    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    note_rows = conn.execute(
        f"""
        SELECT
            Z_PK AS pk,
            ZUNIQUEIDENTIFIER AS uuid,
            ZTITLE AS title,
            ZTEXT AS text,
            {encrypted_select}
        FROM ZSFNOTE
        {where_sql}
        ORDER BY Z_PK ASC
        """
    ).fetchall()

    # Load note -> tags mapping.
    junction_table, note_fk_col, tag_fk_col = discover_note_tag_junction(conn)
    tag_rows = conn.execute(
        f"""
        SELECT j."{note_fk_col}" AS note_pk, t.ZTITLE AS tag_title
        FROM "{junction_table}" AS j
        JOIN ZSFNOTETAG AS t ON t.Z_PK = j."{tag_fk_col}"
        WHERE t.ZTITLE IS NOT NULL
        """
    ).fetchall()

    tags_by_pk: dict[int, list[str]] = defaultdict(list)
    for row in tag_rows:
        cleaned_tag = normalize_tag(str(row["tag_title"]))
        if cleaned_tag:
            tags_by_pk[int(row["note_pk"])].append(cleaned_tag)

    # Load note -> attachments mapping if ZSFNOTEFILE exists.
    attachments_by_pk: dict[int, list[BearAttachment]] = defaultdict(list)
    file_table_exists = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ZSFNOTEFILE'"
        ).fetchone()
        is not None
    )
    if file_table_exists:
        file_cols = get_table_columns(conn, "ZSFNOTEFILE")
        if {"ZNOTE", "ZUNIQUEIDENTIFIER", "ZFILENAME"}.issubset(file_cols):
            file_where = ["ZNOTE IS NOT NULL", "ZFILENAME IS NOT NULL"]
            if "ZPERMANENTLYDELETED" in file_cols:
                file_where.append("COALESCE(ZPERMANENTLYDELETED, 0) = 0")
            if "ZUNUSED" in file_cols:
                file_where.append("COALESCE(ZUNUSED, 0) = 0")

            file_rows = conn.execute(
                f"""
                SELECT
                    ZNOTE AS note_pk,
                    ZUNIQUEIDENTIFIER AS uuid,
                    ZFILENAME AS filename
                FROM ZSFNOTEFILE
                WHERE {' AND '.join(file_where)}
                ORDER BY Z_PK ASC
                """
            ).fetchall()

            for row in file_rows:
                asset_uuid = str(row["uuid"] or "")
                filename = str(row["filename"] or "")
                if not asset_uuid or not filename:
                    continue
                src_path = find_attachment_on_disk(local_files_dir, asset_uuid, filename)
                attachments_by_pk[int(row["note_pk"])].append(
                    BearAttachment(
                        uuid=asset_uuid,
                        filename=filename,
                        source_path=src_path,
                    )
                )

    normalized_root = normalize_tag(root_tag) if root_tag else None
    root_lower = normalized_root.lower() if normalized_root else None
    root_prefix = f"{root_lower}/" if root_lower else None

    notes: list[BearNote] = []
    for row in note_rows:
        pk = int(row["pk"])
        note_tags = tuple(sorted(set(tags_by_pk.get(pk, ())), key=str.lower))

        if root_lower is not None and root_prefix is not None:
            if not any(
                t.lower() == root_lower or t.lower().startswith(root_prefix)
                for t in note_tags
            ):
                continue

        title = str(row["title"] or "").strip() or "Untitled"
        if int(row["encrypted"]) == 1 or row["text"] is None:
            stats.skipped_locked += 1
            if verbose:
                print(f"  [skip locked] {title}")
            continue

        notes.append(
            BearNote(
                pk=pk,
                uuid=str(row["uuid"]),
                title=title,
                text=str(row["text"]),
                tags=note_tags,
                attachments=tuple(attachments_by_pk.get(pk, ())),
            )
        )

    return notes


def resolve_subtag(
    note_tags: Sequence[str], root_tag: str | None
) -> tuple[str | None, list[str]]:
    """Choose the deepest descendant subtag under `root_tag` for folder placement.

    Returns `(chosen_subtag, other_sibling_subtags)`. Returns `(None, [])` when
    the note belongs directly at the root of the output directory.
    """
    candidates: list[str] = []
    if root_tag:
        prefix = normalize_tag(root_tag).lower() + "/"
        for tag in note_tags:
            if tag.lower().startswith(prefix):
                suffix = tag[len(prefix) :].strip("/")
                if suffix:
                    candidates.append(suffix)
    else:
        candidates = [t for t in note_tags if t]

    if not candidates:
        return None, []

    # Drop ancestor tags that are strict prefixes of a deeper tag on the same note.
    lowered = [c.lower() for c in candidates]
    leaf_candidates = [
        c
        for c, c_low in zip(candidates, lowered, strict=True)
        if not any(other.startswith(c_low + "/") for other in lowered)
    ]

    leaf_candidates.sort(key=lambda s: (-s.count("/"), s.lower()))
    return leaf_candidates[0], leaf_candidates[1:]


def plan_exports(
    notes: Sequence[BearNote],
    output_dir: Path,
    root_tag: str | None,
    verbose: bool = False,
) -> list[PlannedExport]:
    """Assign deterministic destination paths for all exported notes."""
    preliminary: list[tuple[BearNote, Path, str, str | None]] = []
    collisions: dict[tuple[Path, str], list[BearNote]] = defaultdict(list)

    for note in notes:
        subtag, siblings = resolve_subtag(note.tags, root_tag)
        if siblings and verbose:
            print(
                f"  [multi-subtag] {note.title!r}: using {subtag!r} "
                f"(ignoring {', '.join(repr(s) for s in siblings)})"
            )

        if subtag:
            sub_dir = output_dir.joinpath(
                *(slugify_segment(part) for part in subtag.split("/"))
            )
        else:
            sub_dir = output_dir

        base_slug = slugify_segment(note.title)
        preliminary.append((note, sub_dir, base_slug, subtag))
        collisions[(sub_dir, base_slug)].append(note)

    # Also ensure asset folder slugs (`notes/assets/<note-slug>/`) stay unique across notes.
    slug_counts: dict[str, int] = defaultdict(int)
    for _, _, base_slug, _ in preliminary:
        slug_counts[base_slug] += 1

    planned: list[PlannedExport] = []
    for note, sub_dir, base_slug, subtag in preliminary:
        if len(collisions[(sub_dir, base_slug)]) > 1:
            filename_slug = f"{base_slug}-{note.uuid[:8].lower()}"
        else:
            filename_slug = base_slug

        note_asset_slug = (
            f"{base_slug}-{note.uuid[:8].lower()}"
            if slug_counts[base_slug] > 1
            else base_slug
        )

        planned.append(
            PlannedExport(
                note=note,
                dest_path=sub_dir / f"{filename_slug}.md",
                note_slug=note_asset_slug,
                subtag=subtag,
            )
        )

    planned.sort(key=lambda item: item.dest_path.as_posix())
    return planned


def transform_markdown_prose(text: str, transform_fn: Callable[[str], str]) -> str:
    """Apply `transform_fn` only to Markdown prose, skipping fenced & inline code."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in lines:
        stripped_line = line.rstrip("\r\n")
        fence_match = FENCE_RE.match(stripped_line)

        if not in_fence:
            if fence_match:
                marker = fence_match.group(1)
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                out.append(line)
                continue
        else:
            if (
                fence_match
                and fence_match.group(1)[0] == fence_char
                and len(fence_match.group(1)) >= fence_len
                and stripped_line.strip() == fence_match.group(1)
            ):
                in_fence = False
                fence_char = ""
                fence_len = 0
            out.append(line)
            continue

        # Outside fenced code blocks: protect inline code spans on this line.
        parts: list[str] = []
        last_idx = 0
        for code_match in INLINE_CODE_RE.finditer(line):
            if code_match.start() > last_idx:
                parts.append(transform_fn(line[last_idx : code_match.start()]))
            parts.append(code_match.group(0))
            last_idx = code_match.end()
        if last_idx < len(line):
            parts.append(transform_fn(line[last_idx:]))
        out.append("".join(parts))

    return "".join(out)


def build_note_attachment_plan(
    export: PlannedExport, assets_root: Path
) -> tuple[dict[str, tuple[BearAttachment, Path]], dict[str, tuple[BearAttachment, Path]]]:
    """Build lookup maps from Bear markdown reference -> `(BearAttachment, dest_path)`."""
    note_assets_dir = assets_root / export.note_slug
    sanitized_counts: dict[str, int] = defaultdict(int)
    for att in export.note.attachments:
        sanitized_counts[sanitize_asset_filename(att.filename)] += 1

    exact_map: dict[str, tuple[BearAttachment, Path]] = {}
    lower_map: dict[str, tuple[BearAttachment, Path]] = {}

    for att in export.note.attachments:
        clean_name = sanitize_asset_filename(att.filename)
        if sanitized_counts[clean_name] > 1:
            clean_name = f"{att.uuid[:8].lower()}-{clean_name}"
        dest_asset_path = note_assets_dir / clean_name

        keys = {
            att.filename,
            unquote(att.filename),
            f"{att.uuid}/{att.filename}",
            f"{att.uuid}/{unquote(att.filename)}",
        }
        for key in keys:
            exact_map.setdefault(key, (att, dest_asset_path))
            lower_map.setdefault(key.lower(), (att, dest_asset_path))

    return exact_map, lower_map


def rewrite_note_content(
    export: PlannedExport,
    by_id: dict[str, PlannedExport],
    by_title: dict[str, PlannedExport],
    assets_root: Path,
    planned_assets: dict[Path, Path],
    stats: ExportStats,
    verbose: bool = False,
) -> str:
    """Rewrite Bear attachment paths and internal Bear links to relative Markdown."""
    exact_assets, lower_assets = build_note_attachment_plan(export, assets_root)

    def lookup_attachment(raw_target: str) -> tuple[BearAttachment, Path] | None:
        cleaned = raw_target.strip()
        if cleaned.startswith("<") and cleaned.endswith(">"):
            cleaned = cleaned[1:-1].strip()
        decoded = unquote(cleaned)
        for candidate in (
            cleaned,
            decoded,
            Path(decoded).name,
        ):
            if candidate in exact_assets:
                return exact_assets[candidate]
            if candidate.lower() in lower_assets:
                return lower_assets[candidate.lower()]
        return None

    def register_asset(att: BearAttachment, dest_asset_path: Path) -> str | None:
        if att.source_path is None or not att.source_path.is_file():
            stats.missing_assets += 1
            print(
                f"  [warn] Missing attachment file for {export.note.title!r}: "
                f"{att.uuid}/{att.filename}",
                file=sys.stderr,
            )
            return None
        planned_assets[dest_asset_path] = att.source_path
        return relative_posix(export.dest_path.parent, dest_asset_path)

    def replace_md_asset(match: re.Match[str]) -> str:
        prefix = match.group(1)
        inner = match.group(2).strip()
        title_part = ""

        title_match = LINK_TITLE_RE.match(inner)
        if title_match:
            raw_target = title_match.group(1).strip()
            title_part = f" {title_match.group(2)}"
        else:
            raw_target = inner

        lower_target = raw_target.lstrip("<").lower()
        if lower_target.startswith(
            ("http://", "https://", "mailto:", "bear://", "data:", "#")
        ):
            return match.group(0)

        found = lookup_attachment(raw_target)
        if not found:
            return match.group(0)

        att, dest_asset_path = found
        rel_asset = register_asset(att, dest_asset_path)
        if rel_asset is None:
            return match.group(0)

        return f"{prefix}({rel_asset}{title_part})"

    def replace_bear1_asset(match: re.Match[str]) -> str:
        kind = match.group(1)
        raw_target = match.group(2).strip()
        found = lookup_attachment(raw_target)
        if not found:
            return match.group(0)

        att, dest_asset_path = found
        rel_asset = register_asset(att, dest_asset_path)
        if rel_asset is None:
            return match.group(0)

        if kind == "image":
            return f"![]({rel_asset})"
        return f"[{att.filename}]({rel_asset})"

    def replace_bear_url(match: re.Match[str]) -> str:
        label = match.group(1)
        url = match.group(2)
        parsed = urlparse(url)
        params = parse_qs(parsed.query)

        target_export: PlannedExport | None = None
        note_ids = params.get("id")
        if note_ids:
            target_export = by_id.get(note_ids[0].strip().lower())

        if target_export is None:
            titles = params.get("title")
            if titles:
                target_export = by_title.get(titles[0].strip().lower())

        if target_export is None:
            stats.unresolved_links += 1
            if verbose:
                print(f"  [unresolved bear://] in {export.note.title!r}: {url}")
            return match.group(0)

        header = params.get("header", [None])[0]
        anchor = f"#{github_heading_slug(header)}" if header else ""

        if target_export.note.uuid == export.note.uuid and anchor:
            return f"[{label}]({anchor})"

        rel = relative_posix(export.dest_path.parent, target_export.dest_path)
        return f"[{label}]({rel}{anchor})"

    def replace_wiki_link(match: re.Match[str]) -> str:
        raw_inner = match.group(1)
        pipe_parts = UNESCAPED_PIPE_RE.split(raw_inner, maxsplit=1)
        raw_target = pipe_parts[0].replace(r"\|", "|")
        alias = pipe_parts[1].replace(r"\|", "|").strip() if len(pipe_parts) == 2 else None

        # Same-note heading link: [[/Heading]] or [[/Heading|Alias]]
        if raw_target.startswith("/"):
            heading = raw_target[1:].replace(r"\/", "/").strip()
            if not heading:
                return match.group(0)
            label = alias or heading
            return f"[{label}](#{github_heading_slug(heading)})"

        # First check full target against exported note titles (handles titles with `/`).
        unescaped_full = raw_target.replace(r"\/", "/").strip()
        target_export = by_title.get(unescaped_full.lower())
        if target_export is not None:
            label = alias or unescaped_full
            rel = relative_posix(export.dest_path.parent, target_export.dest_path)
            return f"[{label}]({rel})"

        # Next check `Note Title/Heading` form.
        slash_parts = UNESCAPED_SLASH_RE.split(raw_target, maxsplit=1)
        if len(slash_parts) == 2:
            note_title = slash_parts[0].replace(r"\/", "/").strip()
            heading = slash_parts[1].replace(r"\/", "/").strip()
            target_export = by_title.get(note_title.lower())
            if target_export is not None:
                anchor = f"#{github_heading_slug(heading)}" if heading else ""
                label = alias or (f"{note_title} — {heading}" if heading else note_title)
                if target_export.note.uuid == export.note.uuid and anchor:
                    return f"[{label}]({anchor})"
                rel = relative_posix(export.dest_path.parent, target_export.dest_path)
                return f"[{label}]({rel}{anchor})"

        stats.unresolved_links += 1
        if verbose:
            print(f"  [unresolved wiki link] in {export.note.title!r}: {match.group(0)}")
        return match.group(0)

    def rewrite_prose_segment(segment: str) -> str:
        updated = BEAR1_ASSET_RE.sub(replace_bear1_asset, segment)
        updated = MD_LINK_OR_IMAGE_RE.sub(replace_md_asset, updated)
        updated = BEAR_URL_LINK_RE.sub(replace_bear_url, updated)
        updated = WIKI_LINK_RE.sub(replace_wiki_link, updated)
        return updated

    normalized_text = export.note.text.replace("\r\n", "\n").replace("\r", "\n")
    rewritten = transform_markdown_prose(normalized_text, rewrite_prose_segment)
    if not rewritten.endswith("\n"):
        rewritten += "\n"
    return rewritten


def write_text_if_changed(path: Path, content: str, dry_run: bool) -> str:
    """Write UTF-8 text only when creating or changing a file. Returns status."""
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == content:
            return "unchanged"
        status = "updated"
    else:
        status = "created"

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return status


def copy_asset_if_changed(src: Path, dst: Path, dry_run: bool) -> bool:
    """Copy asset bytes only when missing or modified. Returns True if copied."""
    if dst.exists() and dst.read_bytes() == src.read_bytes():
        return False
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return True


def prune_stale_files(
    output_dir: Path,
    assets_root: Path,
    expected_notes: set[Path],
    expected_assets: set[Path],
    dry_run: bool,
    stats: ExportStats,
) -> None:
    """Remove stale exported `.md` files and unused assets, preserving `.gitkeep`."""
    if not output_dir.exists():
        return

    # Prune stale Markdown files.
    for md_path in sorted(output_dir.rglob("*.md")):
        if md_path.resolve() not in expected_notes:
            stats.notes_pruned += 1
            rel = md_path.relative_to(output_dir)
            prefix = "[dry-run prune]" if dry_run else "[pruned]"
            print(f"  {prefix} {rel}")
            if not dry_run:
                md_path.unlink()

    # Prune stale asset files (never touching dotfiles such as .gitkeep).
    if assets_root.exists():
        for asset_path in sorted(assets_root.rglob("*")):
            if not asset_path.is_file() or asset_path.name.startswith("."):
                continue
            if asset_path.resolve() not in expected_assets:
                stats.assets_pruned += 1
                rel = asset_path.relative_to(output_dir)
                prefix = "[dry-run prune asset]" if dry_run else "[pruned asset]"
                print(f"  {prefix} {rel}")
                if not dry_run:
                    asset_path.unlink()

    # Clean up completely empty directories (directories with `.gitkeep` are kept).
    if not dry_run:
        for dir_path in sorted(
            (p for p in output_dir.rglob("*") if p.is_dir()),
            key=lambda p: len(p.parts),
            reverse=True,
        ):
            if dir_path == output_dir or dir_path == assets_root:
                continue
            if not any(dir_path.iterdir()):
                dir_path.rmdir()


def export_bear_notes(
    db_path: Path,
    output_dir: Path,
    root_tag: str | None,
    include_archived: bool = False,
    prune: bool = False,
    dry_run: bool = False,
    verbose: bool = False,
) -> ExportStats:
    """Run the end-to-end Bear Markdown export pipeline."""
    stats = ExportStats()
    output_dir = output_dir.resolve()
    assets_root = output_dir / "assets"
    local_files_dir = db_path.parent / "Local Files"

    with open_bear_db_snapshot(db_path) as conn:
        notes = load_bear_notes(
            conn=conn,
            local_files_dir=local_files_dir,
            root_tag=root_tag,
            include_archived=include_archived,
            stats=stats,
            verbose=verbose,
        )

    planned_exports = plan_exports(notes, output_dir, root_tag, verbose=verbose)
    by_id = {item.note.uuid.lower(): item for item in planned_exports}
    by_title = {item.note.title.strip().lower(): item for item in planned_exports}

    planned_assets: dict[Path, Path] = {}
    expected_notes: set[Path] = set()

    for export in planned_exports:
        expected_notes.add(export.dest_path.resolve())
        content = rewrite_note_content(
            export=export,
            by_id=by_id,
            by_title=by_title,
            assets_root=assets_root,
            planned_assets=planned_assets,
            stats=stats,
            verbose=verbose,
        )
        status = write_text_if_changed(export.dest_path, content, dry_run=dry_run)
        rel = export.dest_path.relative_to(output_dir)

        if status == "created":
            stats.notes_created += 1
            label = "[dry-run create]" if dry_run else "[created]"
            print(f"  {label} {rel}")
        elif status == "updated":
            stats.notes_updated += 1
            label = "[dry-run update]" if dry_run else "[updated]"
            print(f"  {label} {rel}")
        else:
            stats.notes_unchanged += 1
            if verbose:
                print(f"  [unchanged] {rel}")

    expected_assets: set[Path] = set()
    for dest_asset_path, src_asset_path in sorted(planned_assets.items()):
        expected_assets.add(dest_asset_path.resolve())
        copied = copy_asset_if_changed(src_asset_path, dest_asset_path, dry_run=dry_run)
        rel = dest_asset_path.relative_to(output_dir)
        if copied:
            stats.assets_copied += 1
            label = "[dry-run asset]" if dry_run else "[copied asset]"
            print(f"  {label} {rel}")
        else:
            stats.assets_unchanged += 1
            if verbose:
                print(f"  [unchanged asset] {rel}")

    if prune:
        prune_stale_files(
            output_dir=output_dir,
            assets_root=assets_root,
            expected_notes=expected_notes,
            expected_assets=expected_assets,
            dry_run=dry_run,
            stats=stats,
        )

    return stats


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Extract Markdown notes and attachments from Bear's local macOS "
            "SQLite database into the repository's notes/ directory."
        )
    )
    tag_group = parser.add_mutually_exclusive_group()
    tag_group.add_argument(
        "--tag",
        default=DEFAULT_TAG,
        help=(
            "Bear tag to export, including nested subtags "
            f"(default: {DEFAULT_TAG!r})."
        ),
    )
    tag_group.add_argument(
        "--all-notes",
        action="store_true",
        help="Export all non-trashed Bear notes regardless of tag.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Destination root directory (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to Bear's database.sqlite (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--include-archived",
        action="store_true",
        help="Include archived Bear notes (excluded by default).",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help=(
            "Delete previously exported .md files and unused assets under "
            "--output that are no longer in the export set (keeps .gitkeep)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned file writes and deletions without modifying disk.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print unchanged files, multi-subtag notices, and unresolved links.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    root_tag = None if args.all_notes else normalize_tag(args.tag)

    mode_label = "Dry run" if args.dry_run else "Exporting"
    scope_label = f"#{root_tag}#" if root_tag else "all notes"
    print(f"{mode_label} Bear notes ({scope_label}) -> {args.output}")

    try:
        stats = export_bear_notes(
            db_path=args.db_path.expanduser(),
            output_dir=args.output.expanduser(),
            root_tag=root_tag,
            include_archived=args.include_archived,
            prune=args.prune,
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
    except PermissionError as exc:
        print(
            f"Error: Permission denied reading Bear data ({exc}).\n"
            "On macOS, grant Full Disk Access to your terminal app in:\n"
            "  System Settings -> Privacy & Security -> Full Disk Access\n"
            "or pass a readable copy via --db-path.",
            file=sys.stderr,
        )
        return 1
    except (FileNotFoundError, sqlite3.Error, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(
        "\nSummary: "
        f"{stats.notes_created} created, "
        f"{stats.notes_updated} updated, "
        f"{stats.notes_unchanged} unchanged"
        + (f", {stats.notes_pruned} pruned" if args.prune else "")
        + f" | assets: {stats.assets_copied} copied, {stats.assets_unchanged} unchanged"
        + (f", {stats.assets_pruned} pruned" if args.prune else "")
    )
    if stats.skipped_locked:
        print(f"  Skipped locked/encrypted notes: {stats.skipped_locked}")
    if stats.missing_assets:
        print(f"  Missing attachment files on disk: {stats.missing_assets}")
    if stats.unresolved_links and args.verbose:
        print(
            f"  Unresolved external Bear links kept as-is: {stats.unresolved_links}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
