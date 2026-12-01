"""`imports:` — take variables, figures and tables from another manifest.

    imports:
      - from: ../../../shared            # a folder holding manifest.yaml, or a YAML file
        variables: [cohort_size, effect_size]
        figures: [study_design]
        tables: all
      - from: ../proposal                # another document
        variables: {BUDGET: total_budget}   # local name: name over there

`from` is relative to the manifest that declares it. Each of `variables`,
`figures` and `tables` is `all`, a list of names, or a `local: remote` mapping
(a list item may be a one-key mapping too). An entry that names none of the
three imports everything the target declares.

The target can be any manifest that follows the shared shape: a `shared/`
folder, a document-sanity document (`src/<doc>/`) or a presentation-sanity
project. It is read with a small tolerant reader, never as a project of either
tool, so a folder that is neither still works.

What an import means, identically in document-sanity and presentation-sanity
(this file is the same in both; `tests/test_imports_contract.py` holds each to
the same fixture):

- **Variables** are a bare value, or a mapping with `value` and optionally
  `format` plus provenance, written flat (`description`, `source`, `data`,
  `command`, `updated`) or nested under `provenance:`. Nested wins per field.
- **Figures** are found as files: the entry's `formats` / `source` paths, then
  `figures/<id>/<id>.<ext>` (document-sanity's layout), then
  `public/figures/<id>.<ext>` (what presentation-sanity exports).
- **Tables** are a `source` file and a `format` (csv, tsv, markdown, latex;
  taken from the extension when unset).

An import either resolves or fails the command: a missing target, a name the
target doesn't declare, a name that is also defined locally (or imported
twice), a variable with no `value`, a figure with no file, a table whose file
is missing. Nothing degrades to a placeholder. Only what the target declares
itself can be imported; its own `imports:` are not followed. A target whose
`metadata.notice` is set (CUI, distribution statements) is refused unless the
entry says `allow_notice: true` or the importer carries a notice itself.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

KINDS = ("variables", "figures", "tables")
PROVENANCE_FIELDS = ("description", "source", "data", "command", "updated")
# Files that are a figure (something a page or a PDF can show), as opposed to
# what one is drawn in (.excalidraw, .drawio, .py).
ARTIFACT_EXTS = ("pdf", "png", "jpg", "jpeg", "svg", "html", "htm", "eps", "gif", "bmp", "webp")
TABLE_FORMATS = {".csv": "csv", ".tsv": "tsv", ".md": "markdown", ".markdown": "markdown", ".tex": "latex"}


class ImportsError(ValueError):
    """An `imports:` entry that can't be honoured. Never degraded to a warning."""


# ── the shared shape ─────────────────────────────────────────────────────────

def normalize_provenance(raw: Any) -> dict[str, Any]:
    """Provenance fields from a mapping, flat or under `provenance:`.

    Returns only the fields that are set; `data` is always a list of strings.
    """
    if not isinstance(raw, dict):
        return {}
    nested = raw.get("provenance")
    nested = nested if isinstance(nested, dict) else {}
    out: dict[str, Any] = {}
    for key in PROVENANCE_FIELDS:
        value = nested.get(key, raw.get(key))
        if value is None or value == "" or value == []:
            continue
        if key == "data":
            value = [str(v) for v in (value if isinstance(value, list) else [value])]
        elif key == "updated":
            value = str(value)  # YAML reads a bare 2026-04-21 as a date
        out[key] = value
    return out


def normalize_variable(raw: Any) -> dict[str, Any]:
    """`{"value", "format", "provenance"}` for one `variables:` entry.

    A mapping without `value` has no value here (`has_value` is False); what
    that means is the caller's business, since the two tools read it
    differently for their own manifests.
    """
    if isinstance(raw, dict) and "value" in raw:
        fmt = raw.get("format")
        return {
            "value": raw["value"],
            "format": str(fmt) if fmt not in (None, "") else None,
            "provenance": normalize_provenance(raw),
            "has_value": True,
        }
    return {
        "value": None if isinstance(raw, dict) else raw,
        "format": None,
        "provenance": {},
        "has_value": not isinstance(raw, dict),
    }


@dataclass
class ImportedVariable:
    name: str                 # the name used locally
    remote: str               # the name in the target
    value: Any
    format: str | None
    provenance: dict[str, Any]
    origin: str               # the target manifest, relative to the importer's folder
    origin_path: Path


@dataclass
class ImportedFigure:
    name: str
    remote: str
    artifacts: dict[str, Path]            # extension → file
    by_target: dict[str, Path]            # explicit `formats:` entries (pdf, html, preview, word)
    spec: dict[str, Any]                  # the target's entry, as written
    provenance: dict[str, Any]
    origin: str
    origin_path: Path

    def best(self, extensions: tuple[str, ...], target: str | None = None) -> Path | None:
        """The file to use: an explicit `formats[target]`, else the first extension present."""
        if target and target in self.by_target:
            return self.by_target[target]
        for ext in extensions:
            if ext in self.artifacts:
                return self.artifacts[ext]
        return None

    @property
    def files(self) -> list[Path]:
        seen: dict[Path, None] = {}
        for path in (*self.by_target.values(), *self.artifacts.values()):
            seen.setdefault(path, None)
        return list(seen)


@dataclass
class ImportedTable:
    name: str
    remote: str
    source: Path
    format: str
    provenance: dict[str, Any]
    origin: str
    origin_path: Path


@dataclass
class Imports:
    variables: dict[str, ImportedVariable] = field(default_factory=dict)
    figures: dict[str, ImportedFigure] = field(default_factory=dict)
    tables: dict[str, ImportedTable] = field(default_factory=dict)
    sources: list[Path] = field(default_factory=list)   # every manifest that was read

    def __bool__(self) -> bool:
        return bool(self.variables or self.figures or self.tables)


# ── reading a target ─────────────────────────────────────────────────────────

def _target_manifest(importer: Path, spec: str) -> Path:
    base = (importer.parent / spec).resolve()
    if base.is_dir():
        path = base / "manifest.yaml"
        if not path.is_file():
            raise ImportsError(
                f"{importer}: imports from {spec!r}, but {base} has no manifest.yaml"
            )
        return path
    if base.is_file():
        return base
    raise ImportsError(
        f"{importer}: imports from {spec!r}, which doesn't exist (looked for {base})"
    )


def _read(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ImportsError(f"{path}: not valid YAML ({e})") from e
    if not isinstance(raw, dict):
        raise ImportsError(f"{path}: expected a mapping at the top level")
    return raw


def _selection(want: Any, available: dict[str, Any], kind: str, where: str) -> list[tuple[str, str]]:
    """`(local, remote)` pairs for one of `variables` / `figures` / `tables`."""
    if want is None or want is False:
        return []
    if want is True or (isinstance(want, str) and want.strip().lower() in ("all", "*")):
        return [(str(k), str(k)) for k in available]
    if isinstance(want, str):
        want = [want]
    pairs: list[tuple[str, str]] = []
    if isinstance(want, dict):
        pairs = [(str(local), str(remote)) for local, remote in want.items()]
    elif isinstance(want, list):
        for item in want:
            if isinstance(item, dict):
                pairs.extend((str(local), str(remote)) for local, remote in item.items())
            else:
                pairs.append((str(item), str(item)))
    else:
        raise ImportsError(
            f"{where}: `{kind}:` must be `all`, a list of names, or a `local: remote` mapping"
        )
    return pairs


def figure_files(target_dir: Path, fig_id: str, spec: Any) -> tuple[dict[str, Path], dict[str, Path]]:
    """Where figure `fig_id` of the manifest in `target_dir` lives on disk.

    Returns (extension → file, target → file). The second holds the entry's
    explicit `formats:` paths, keyed by build target as written.
    """
    spec = spec if isinstance(spec, dict) else {}
    artifacts: dict[str, Path] = {}
    by_target: dict[str, Path] = {}

    def offer(path: Path) -> Path | None:
        """`path`, or `path` with a known extension when it has none on disk."""
        if path.is_file():
            if path.suffix.lstrip(".").lower() in ARTIFACT_EXTS:
                return path
            return None
        for ext in ARTIFACT_EXTS:
            candidate = path.with_suffix(f".{ext}")
            if candidate.is_file():
                return candidate
        return None

    formats = spec.get("formats")
    if isinstance(formats, dict):
        for target, rel in formats.items():
            found = offer((target_dir / str(rel)).resolve())
            if found is not None:
                by_target[str(target)] = found
                artifacts.setdefault(found.suffix.lstrip(".").lower(), found)
    source = spec.get("source")
    if isinstance(source, str) and source.strip():
        found = offer((target_dir / source).resolve())
        if found is not None:
            artifacts.setdefault(found.suffix.lstrip(".").lower(), found)
    for folder in (target_dir / "figures" / fig_id, target_dir / "public" / "figures"):
        for ext in ARTIFACT_EXTS:
            candidate = folder / f"{fig_id}.{ext}"
            if candidate.is_file():
                artifacts.setdefault(ext, candidate.resolve())
    return artifacts, by_target


# ── resolving ────────────────────────────────────────────────────────────────

def resolve_imports(
    importer: Path,
    raw: dict[str, Any],
    *,
    local: dict[str, set[str]] | None = None,
    importer_has_notice: bool = False,
) -> Imports:
    """Everything `raw["imports"]` brings into the manifest at `importer`.

    `local` names what the importer already defines per kind; an import that
    would shadow one is an error. Raises ImportsError; never returns a partial
    result.
    """
    importer = importer.resolve()
    entries = raw.get("imports")
    out = Imports()
    if entries is None:
        return out
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        raise ImportsError(f"{importer}: `imports:` must be a list")
    local = {kind: set(map(str, (local or {}).get(kind, ()))) for kind in KINDS}
    taken: dict[str, dict[str, str]] = {kind: {} for kind in KINDS}   # local name → origin

    for n, entry in enumerate(entries, 1):
        if isinstance(entry, str):
            entry = {"from": entry}
        if not isinstance(entry, dict) or not entry.get("from"):
            raise ImportsError(
                f"{importer}: imports[{n}] needs a `from:` (a folder with manifest.yaml, or a YAML file)"
            )
        unknown = [k for k in entry if k not in ("from", "allow_notice", *KINDS)]
        if unknown:
            raise ImportsError(
                f"{importer}: imports[{n}] has unknown key(s) {', '.join(map(str, unknown))} "
                f"(expected from, {', '.join(KINDS)}, allow_notice)"
            )
        spec = str(entry["from"])
        target = _target_manifest(importer, spec)
        if target == importer:
            raise ImportsError(f"{importer}: imports[{n}] points at this manifest itself")
        target_raw = _read(target)
        target_dir = target.parent
        origin = Path(os.path.relpath(target, importer.parent)).as_posix()
        where = f"{importer}: imports from {origin}"
        if target not in out.sources:
            out.sources.append(target)

        notice = (target_raw.get("metadata") or {}).get("notice") if isinstance(
            target_raw.get("metadata"), dict) else None
        if notice and not (entry.get("allow_notice") or importer_has_notice):
            raise ImportsError(
                f"{where}: that manifest carries a notice (metadata.notice), so what it "
                "holds may not be free to publish elsewhere. Add `allow_notice: true` to "
                "this import once the owner has agreed."
            )

        everything = not any(kind in entry for kind in KINDS)
        for kind in KINDS:
            available = target_raw.get(kind) or {}
            if not isinstance(available, dict):
                raise ImportsError(f"{target}: `{kind}:` must be a mapping")
            available = {str(k): v for k, v in available.items()}
            want = "all" if everything else entry.get(kind)
            for name, remote in _selection(want, available, kind, where):
                if remote not in available:
                    hint = ""
                    if target_raw.get("imports"):
                        hint = (" It may be imported there; imports are not passed on, "
                                "so import it from the manifest that defines it.")
                    have = ", ".join(sorted(available)) or "none"
                    raise ImportsError(
                        f"{where}: no {kind[:-1]} `{remote}` there (it has: {have}).{hint}"
                    )
                if name in local[kind]:
                    raise ImportsError(
                        f"{where}: {kind[:-1]} `{name}` is also defined in this manifest. "
                        "One name, one source: remove one, or import it under another "
                        f"name (`{kind}: {{other_name: {remote}}}`)."
                    )
                if name in taken[kind]:
                    raise ImportsError(
                        f"{where}: {kind[:-1]} `{name}` is already imported from "
                        f"{taken[kind][name]}. Import one of them under another name "
                        f"(`{kind}: {{other_name: {remote}}}`)."
                    )
                taken[kind][name] = origin
                item = available[remote]
                if kind == "variables":
                    v = normalize_variable(item)
                    if not v["has_value"]:
                        raise ImportsError(f"{where}: variable `{remote}` has no `value`")
                    out.variables[name] = ImportedVariable(
                        name, remote, v["value"], v["format"], v["provenance"], origin, target)
                elif kind == "figures":
                    artifacts, by_target = figure_files(target_dir, remote, item)
                    if not artifacts:
                        raise ImportsError(
                            f"{where}: figure `{remote}` has no file to show. Looked for "
                            f"its `source`/`formats`, figures/{remote}/{remote}.<ext> and "
                            f"public/figures/{remote}.<ext> under {target_dir} "
                            "(a figure drawn in a presentation needs exporting first: "
                            "`presentation-sanity build-figures`)."
                        )
                    out.figures[name] = ImportedFigure(
                        name, remote, artifacts, by_target,
                        dict(item) if isinstance(item, dict) else {},
                        normalize_provenance(item), origin, target)
                else:
                    source = item.get("source") if isinstance(item, dict) else None
                    if not source:
                        raise ImportsError(f"{where}: table `{remote}` has no `source`")
                    path = (target_dir / str(source)).resolve()
                    if not path.is_file():
                        raise ImportsError(
                            f"{where}: table `{remote}` points at {source}, which doesn't "
                            f"exist (looked for {path})"
                        )
                    fmt = str(item.get("format") or TABLE_FORMATS.get(path.suffix.lower(), "latex")).lower()
                    out.tables[name] = ImportedTable(
                        name, remote, path, fmt, normalize_provenance(item), origin, target)
    return out
