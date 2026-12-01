"""`imports:` and `tables:` in a project manifest: what reaches the page.

The contract itself (what resolves, what is refused) is in
test_imports_contract.py; this covers presentation-sanity's side of it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from presentation_sanity import check, resolved, vitepress
from presentation_sanity.cli import main
from presentation_sanity.manifest import ManifestError, load_manifest
from presentation_sanity.project import load_project

FIXTURE = Path(__file__).parent / "fixtures" / "imports"
TEMPLATE = Path(resolved.__file__).parent / "template"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "t")
    # The fixture is manifests and content only; the Vue layer is the template's.
    shutil.copytree(TEMPLATE / "shared", tmp_path / "t" / "talks" / "shared")
    return tmp_path / "t"


@pytest.fixture
def talks(tree: Path) -> Path:
    return tree / "talks"


def edit(path: Path, change) -> None:
    raw = yaml.safe_load(path.read_text())
    change(raw)
    path.write_text(yaml.safe_dump(raw, sort_keys=False))


def test_imported_entries_sit_next_to_the_local_ones(talks: Path):
    m = load_project(talks).manifest
    assert {k: v.value for k, v in m.variables.items()} == {
        "talk_count": 3, "cohort_size": 12453, "effect_size": 0.342, "paper_n": 42}
    assert m.variables["cohort_size"].origin == "../shared/manifest.yaml"
    assert m.variables["cohort_size"].format == ","
    assert m.variables["talk_count"].origin is None
    # Nested provenance (document-sanity's shape) reads like the flat one.
    assert m.variables["effect_size"].data == ["data/results.csv", "data/cohort_metadata.tsv"]
    assert set(m.imported_figures) == {"study_design", "local_fig"}
    assert set(m.figures) == {"pipeline"}            # drawn here, exported as before
    assert set(m.tables) == {"cohort"} and m.tables["cohort"].origin == "../shared/manifest.yaml"
    assert len(m.import_sources) == 2 and m.has_imports


def test_a_local_variable_takes_document_sanitys_shape(write):
    root = write({
        "manifest.yaml": """\
variables:
  nested:
    value: 0.5
    format: ".1f"
    provenance:
      description: "nested"
      data: one.csv
      updated: 2026-04-21
""",
        "presentations/a/slides.md": "# a\n",
    })
    v = load_manifest(root).variables["nested"]
    assert (v.value, v.format, v.description, v.data, v.updated) == (
        0.5, ".1f", "nested", ["one.csv"], "2026-04-21")
    assert v.to_json_dict()["description"] == "nested" and "origin" not in v.to_json_dict()


def test_the_resolved_manifest_is_what_components_read(talks: Path):
    m = load_project(talks).manifest
    path = resolved.sync(m)
    assert path == talks / ".cache" / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    assert "imports" not in data and data["metadata"]["title"] == "Talks that import"
    assert data["variables"]["cohort_size"] == {
        "value": 12453, "format": ",",
        "description": "Participants after QC filtering",
        "source": "data/results.csv", "command": "python scripts/qc.py",
        "updated": "2026-09-30", "origin": "../shared/manifest.yaml",
    }
    assert data["variables"]["talk_count"] == {"value": 3, "description": "Talks given this year"}
    # An imported figure's extension is filled in; a local one keeps what it says.
    assert data["figures"]["study_design"]["format"] == "svg"
    assert data["figures"]["local_fig"]["format"] == "png"
    assert data["figures"]["pipeline"]["format"] == "png"
    assert data["tables"]["cohort"]["columns"] == ["Group", "N", "Mean age"]
    assert data["tables"]["cohort"]["rows"] == [
        ["Cases", "6021", "54.2"], ["Controls", "6432", "53.8"]]
    assert data["tables"]["cohort"]["description"] == "Cohort characteristics"


def test_sync_copies_imported_figures_where_both_engines_look(talks: Path, tree: Path):
    resolved.sync(load_project(talks).manifest)
    figures = talks / "public" / "figures"
    assert (figures / "study_design.svg").read_bytes() == (
        tree / "shared/figures/study_design/study_design.svg").read_bytes()
    assert (figures / "local_fig.png").is_file()
    assert not (figures / "study_design.png").exists()     # one file per figure: the best one
    # A new file over there replaces the copy on the next run.
    (tree / "shared/figures/study_design/study_design.svg").write_text("<svg/>")
    resolved.sync(load_project(talks).manifest)
    assert (figures / "study_design.svg").read_text() == "<svg/>"
    # When the best format changes, the old copy goes: one file per figure.
    (tree / "shared/figures/study_design/study_design.svg").unlink()
    m = load_project(talks).manifest
    resolved.sync(m)
    assert sorted(p.name for p in figures.glob("study_design.*")) == ["study_design.png"]
    assert resolved.resolved_dict(m)["figures"]["study_design"]["format"] == "png"


def test_a_changed_shared_value_reaches_the_resolved_manifest(talks: Path, tree: Path):
    resolved.sync(load_project(talks).manifest)
    edit(tree / "shared/manifest.yaml", lambda raw: raw["variables"]["cohort_size"].update(value=99001))
    resolved.sync(load_project(talks).manifest)
    data = yaml.safe_load((talks / ".cache/manifest.yaml").read_text())
    assert data["variables"]["cohort_size"]["value"] == 99001


def test_without_imports_or_tables_nothing_changes(project: Path):
    m = load_project(project).manifest
    assert not resolved.needs_resolved(m)
    stale = project / ".cache" / "manifest.yaml"
    stale.parent.mkdir()
    stale.write_text("old: true\n")
    assert resolved.sync(m) is None and not stale.exists()
    presentation = load_project(project).presentations["solo"]
    assert vitepress._aliases(m, presentation) == {
        "@project": str(project), "@shared": str(project / "shared")}
    resolved.check_slidev_alias(m)      # nothing to check


def test_blogs_alias_the_manifest_before_the_project(talks: Path):
    project = load_project(talks)
    aliases = vitepress._aliases(project.manifest, project.presentations["kickoff"])
    assert aliases[0] == {
        "find": "@project/manifest.yaml",
        "replacement": str(talks / ".cache" / "manifest.yaml"),
    }
    assert [a["find"] for a in aliases[1:]] == ["@project", "@shared"]


def test_decks_are_refused_when_the_vue_layer_cant_see_imports(talks: Path):
    m = load_project(talks).manifest
    resolved.check_slidev_alias(m)      # the current template's layer: fine
    config = talks / "shared" / "vite.config.ts"
    config.write_text("export default { resolve: { alias: { '@project': '..' } } }\n")
    with pytest.raises(ManifestError, match="shared/vite.config.ts doesn't point decks"):
        resolved.check_slidev_alias(m)


def test_check_resolves_imported_references(talks: Path, capsys):
    assert main(["check", "--root", str(talks)]) == 0
    assert "ok: every reference resolves" in capsys.readouterr().out


def test_check_fails_on_an_old_vue_layer(talks: Path, capsys):
    (talks / "shared/vite.config.ts").write_text("export default {}\n")
    (talks / "shared/components/DataTable.vue").unlink()
    (talks / "shared/components/FigureImage.vue").write_text("<template><img/></template>\n")
    assert main(["check", "--root", str(talks)]) == 1
    out = capsys.readouterr().out
    assert "doesn't point decks at the resolved manifest" in out
    assert "shared/components/DataTable.vue doesn't exist" in out
    assert "imported figure(s) local_fig are not SVG" in out


def test_check_names_an_unknown_table_and_figure(talks: Path, capsys):
    deck = talks / "presentations/kickoff/slides.md"
    deck.write_text(deck.read_text() + '\n---\n\n<DataTable table="cohrt" />\n\n<FigureImage figure="study_desing" />\n')
    assert main(["check", "--root", str(talks)]) == 1
    out = capsys.readouterr().out
    assert "no table `cohrt`" in out and "did you mean `cohort`" in out
    assert "did you mean `study_design`" in out


@pytest.mark.parametrize("command", [["check"], ["list"], ["build", "--skip-render"]])
def test_a_broken_import_stops_the_command(talks: Path, command: list[str], capsys):
    edit(talks / "manifest.yaml", lambda raw: raw["imports"][0].update(variables=["nope"]))
    assert main([*command, "--root", str(talks)]) == 2
    assert "no variable `nope` there" in capsys.readouterr().err


def test_imports_belong_to_the_project_manifest(talks: Path):
    (talks / "presentations/kickoff/manifest.yaml").write_text("imports:\n  - ../../../shared\n")
    with pytest.raises(ManifestError, match="imports belong in the project manifest"):
        load_project(talks)


def test_a_single_deck_repo_cant_import(write, tree: Path):
    root = write({
        "solo/manifest.yaml": "imports:\n  - from: ../t/shared\n    variables: [cohort_size]\n",
        "solo/slides.md": "# solo\n",
    })
    with pytest.raises(ManifestError, match="need a project"):
        load_manifest(root / "solo")


def test_tables_local_markdown_and_unshowable(write):
    files = {
        "manifest.yaml": "tables:\n  t:\n    source: tables/t.md\n",
        "tables/t.md": "| A | B |\n|---|:-:|\n| 1 | 2 |\n| 3 |\n",
        "presentations/a/slides.md": "# a\n",
    }
    root = write(files)
    m = load_manifest(root)
    assert m.tables["t"].format == "markdown"
    assert resolved.table_cells(m.tables["t"]) == (["A", "B"], [["1", "2"], ["3", ""]])
    write({"manifest.yaml": "tables:\n  t:\n    source: tables/t.tex\n", "tables/t.tex": "x"})
    with pytest.raises(ManifestError, match="can't be shown in a deck"):
        load_manifest(root)
    write({"manifest.yaml": "tables:\n  t:\n    source: tables/gone.csv\n"})
    with pytest.raises(ManifestError, match="not found"):
        load_manifest(root)


def test_an_imported_figure_needs_a_file_a_page_can_show(talks: Path, tree: Path):
    design = tree / "shared/figures/study_design"
    for f in design.iterdir():
        f.unlink()
    (design / "study_design.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(ManifestError, match="no file a page can show"):
        resolved.sync(load_project(talks).manifest)
