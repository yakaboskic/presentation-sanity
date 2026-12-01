"""The manifest the Vue components read when imports or tables are in play.

`<DataValue>`, `<FigureImage>`, `<DataTable>` and the provenance panel import
`@project/manifest.yaml` at Vite time, so resolving `imports:` in Python alone
would change nothing on the page. Before any engine runs, `sync()` writes
`.cache/manifest.yaml`: the project manifest with imported variables merged
in, each figure's file format filled in, and every table's rows read from its
file. Both engines alias `@project/manifest.yaml` to it (VitePress through the
generated config, Slidev through `shared/vite.config.ts`).

A project with no `imports:` and no `tables:` gets no such file, and the alias
is not set: components read manifest.yaml itself, exactly as before.

`sync()` also copies each imported figure's file to
`public/figures/<key>.<ext>`, where `<FigureImage>` and both engines already
look. That never needs the Excalidraw exporter, so it runs under
`--skip-figures` too.
"""

from __future__ import annotations

import csv
import io
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import yaml

from .manifest import Manifest, ManifestError, Table

RESOLVED = Path(".cache") / "manifest.yaml"
# What a browser shows in an <img>. An imported figure that only exists as a
# PDF or an interactive HTML export can't go on a slide.
WEB_FIGURE_EXTS = ("svg", "png", "jpg", "jpeg", "gif", "webp")
# The line in shared/vite.config.ts that points decks at the resolved file.
ALIAS_MARKER = ".cache/manifest.yaml"


def needs_resolved(manifest: Manifest) -> bool:
    return bool(manifest.has_imports or manifest.tables)


def resolved_path(manifest: Manifest) -> Path:
    return manifest.root / RESOLVED


def imported_figure_file(manifest: Manifest, key: str) -> Path:
    """The file of imported figure `key` to put on a page."""
    fig = manifest.imported_figures[key]
    best = fig.best(WEB_FIGURE_EXTS)
    if best is None:
        have = ", ".join(sorted(p.name for p in fig.files))
        raise ManifestError(
            f"imported figure {key!r} ({fig.origin}) has no file a page can show "
            f"(has: {have}; needs one of: {', '.join(WEB_FIGURE_EXTS)})"
        )
    return best


def table_cells(table: Table) -> tuple[list[str], list[list[str]]]:
    """(columns, rows) of a csv, tsv or markdown pipe table."""
    text = table.source.read_text(encoding="utf-8")
    if table.format == "markdown":
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("|"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(set(c) <= set("-: ") and c for c in cells):
                continue  # the |---|---| rule under the header
            rows.append(cells)
    else:
        sep = "\t" if table.format == "tsv" else ","
        rows = [
            [c.strip() for c in row]
            for row in csv.reader(io.StringIO(text), delimiter=sep)
            if any(c.strip() for c in row)
        ]
    if not rows:
        return [], []
    columns, body = rows[0], rows[1:]
    width = len(columns)
    return columns, [(r + [""] * width)[:width] for r in body]


def resolved_dict(manifest: Manifest) -> dict[str, Any]:
    """manifest.yaml as components should see it: imports resolved, tables read."""
    out = {k: v for k, v in manifest.raw.items() if k != "imports"}
    out["variables"] = {key: v.to_json_dict() for key, v in manifest.variables.items()}

    figures: dict[str, Any] = {}
    for key, raw in (manifest.raw.get("figures") or {}).items():
        figures[str(key)] = dict(raw) if isinstance(raw, dict) else {}
    for key, fig in manifest.imported_figures.items():
        entry: dict[str, Any] = {
            "format": imported_figure_file(manifest, key).suffix.lstrip(".").lower(),
            "origin": fig.origin,
        }
        entry.update(fig.provenance)
        figures[key] = entry
    if figures:
        out["figures"] = figures

    tables: dict[str, Any] = {}
    for key, table in manifest.tables.items():
        columns, rows = table_cells(table)
        entry = {"columns": columns, "rows": rows, **table.provenance}
        if table.origin:
            entry["origin"] = table.origin
        tables[key] = entry
    if tables:
        out["tables"] = tables
    return out


def copy_imported_figures(manifest: Manifest) -> list[Path]:
    """Put each imported figure's file in public/figures/; returns what changed."""
    changed: list[Path] = []
    dest_dir = manifest.root / "public" / "figures"
    for key in manifest.imported_figures:
        src = imported_figure_file(manifest, key)
        dest = dest_dir / f"{key}{src.suffix.lower()}"
        # A copy in another format is left over from before the source changed
        # (its .svg was removed, say). Drop it, so public/ holds one file per
        # imported figure: the one the manifest names.
        for ext in WEB_FIGURE_EXTS:
            stale = dest_dir / f"{key}.{ext}"
            if stale != dest and stale.is_file():
                stale.unlink()
                changed.append(stale)
        if dest.is_file() and dest.read_bytes() == src.read_bytes():
            continue
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        changed.append(dest)
    return changed


def sync(manifest: Manifest, *, verbose: bool = False) -> Path | None:
    """Bring `.cache/manifest.yaml` and the imported figure copies up to date.

    Returns the resolved file, or None when the project needs none (any stale
    one is removed, so a project that drops its last import goes back to
    reading manifest.yaml).
    """
    path = resolved_path(manifest)
    if not needs_resolved(manifest):
        if path.is_file():
            path.unlink()
        return None
    copied = copy_imported_figures(manifest)
    header = (
        "# GENERATED by presentation-sanity from manifest.yaml and what it imports.\n"
        "# Do not edit: change manifest.yaml (or the manifest an entry is imported\n"
        "# from) and build again.\n"
    )
    text = header + yaml.safe_dump(
        resolved_dict(manifest), sort_keys=False, allow_unicode=True
    )
    # Rewrite only on a real change, so a running dev server reloads once.
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if verbose:
        print(
            f"  imports: {sum(1 for v in manifest.variables.values() if v.origin)} variables, "
            f"{len(manifest.imported_figures)} figures ({len(copied)} copied), "
            f"{len(manifest.tables)} tables → {path}",
            file=sys.stderr,
        )
    return path


def check_slidev_alias(manifest: Manifest) -> None:
    """Fail when decks would read manifest.yaml instead of the resolved file.

    VitePress's alias is generated; Slidev's lives in the project's own
    `shared/vite.config.ts`. A project made before imports existed lacks it,
    and its decks would print `??key??` for every imported variable while the
    blog looked right.
    """
    if not needs_resolved(manifest):
        return
    config = manifest.root / "shared" / "vite.config.ts"
    if config.is_file() and ALIAS_MARKER in config.read_text(encoding="utf-8"):
        return
    raise ManifestError(
        "this project's shared/vite.config.ts doesn't point decks at the resolved "
        "manifest, so imported variables and tables would show as ??key?? in "
        f"slides. Add the `@project/manifest.yaml` → `{ALIAS_MARKER}` alias from "
        "the current template's shared/vite.config.ts (see 'Imports' in the "
        "presentation-sanity README)."
    )


def watched_files(manifest: Manifest) -> list[Path]:
    """Files whose change should re-sync during `dev`."""
    files = [manifest.root / "manifest.yaml", *manifest.import_sources]
    for fig in manifest.imported_figures.values():
        files.extend(fig.files)
    files.extend(t.source for t in manifest.tables.values())
    return files


def watch(
    load: Callable[[], Manifest], manifest: Manifest, *, interval: float = 1.0
) -> threading.Thread:
    """Re-sync in the background while a dev server runs.

    With imports, components read `.cache/manifest.yaml`, so an edit to
    manifest.yaml (or to a manifest it imports from) only reaches the page
    once that file is rewritten. This keeps hot reload working.
    """

    def stamp(files: list[Path]) -> dict[Path, float]:
        return {f: f.stat().st_mtime for f in files if f.exists()}

    def loop() -> None:
        current = manifest
        seen = stamp(watched_files(current))
        while True:
            time.sleep(interval)
            now = stamp(watched_files(current))
            if now == seen:
                continue
            seen = now
            try:
                current = load()
                sync(current)
                seen = stamp(watched_files(current))
            except Exception as e:  # noqa: BLE001 — keep the dev server alive
                print(f"  manifest error: {e}", file=sys.stderr)

    thread = threading.Thread(target=loop, name="presentation-sanity-imports", daemon=True)
    thread.start()
    return thread
