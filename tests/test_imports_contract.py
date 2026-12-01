"""The `imports:` contract, held to the fixture both tools share.

This file and tests/fixtures/imports/ are the same in document-sanity and
presentation-sanity, apart from the import line below. See the fixture's
README.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from presentation_sanity import imports as im

FIXTURE = Path(__file__).parent / "fixtures" / "imports"
EXPECTED = json.loads((FIXTURE / "expected.json").read_text())


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "t")
    return tmp_path / "t"


def resolve(manifest: Path, **kwargs) -> im.Imports:
    raw = yaml.safe_load(manifest.read_text())
    local = {kind: set(raw.get(kind) or {}) for kind in im.KINDS}
    return im.resolve_imports(manifest, raw, local=local, **kwargs)


def edit(manifest: Path, change) -> None:
    raw = yaml.safe_load(manifest.read_text())
    change(raw)
    manifest.write_text(yaml.safe_dump(raw, sort_keys=False))


def test_every_variable_shape_reads_the_same():
    raw = yaml.safe_load((FIXTURE / "shared" / "manifest.yaml").read_text())
    for name, want in EXPECTED["shared_variables"].items():
        got = im.normalize_variable(raw["variables"][name])
        assert got["has_value"], name
        assert {k: got[k] for k in ("value", "format", "provenance")} == want, name
    assert not im.normalize_variable(raw["variables"]["no_value"])["has_value"]


@pytest.mark.parametrize("who, manifest", [
    ("paper", "paper/src/manuscript/manifest.yaml"),
    ("talks", "talks/manifest.yaml"),
])
def test_the_fixture_resolves_as_expected(tree: Path, who: str, manifest: str):
    want = EXPECTED[who]
    got = resolve(tree / manifest)
    assert {n: v.value for n, v in got.variables.items()} == want["variables"]
    for name, origin in want["origins"].items():
        assert got.variables[name].origin == origin
    assert {n: sorted(f.artifacts) for n, f in got.figures.items()} == want["figures"]
    assert {n: t.format for n, t in got.tables.items()} == want["tables"]
    for f in got.figures.values():
        assert all(p.is_file() and p.is_absolute() for p in f.files)
    for t in got.tables.values():
        assert t.source.is_file() and t.source.is_absolute()
    assert got.variables["cohort_size"].format == ","
    assert got.variables["effect_size"].provenance["data"] == [
        "data/results.csv", "data/cohort_metadata.tsv"]


def test_two_manifests_may_import_from_each_other(tree: Path):
    # paper ← talks and talks ← paper: imports are not followed, so no cycle.
    assert resolve(tree / "paper/src/manuscript/manifest.yaml").variables["TALK_COUNT"].value == 3
    assert resolve(tree / "talks/manifest.yaml").variables["paper_n"].value == 42


def test_an_entry_with_no_selection_imports_everything(tree: Path):
    m = tree / "talks/manifest.yaml"
    def only_from(raw):
        raw["imports"] = ["../shared"]
        # `no_value` can't be imported, so `all` has to fail on it …
    edit(m, only_from)
    with pytest.raises(im.ImportsError, match="no_value.*no `value`"):
        resolve(m)
    # … and once it has a value, everything comes along.
    edit(tree / "shared/manifest.yaml", lambda raw: raw["variables"]["no_value"].update(value=1))
    got = resolve(m)
    assert set(got.variables) == {"cohort_size", "effect_size", "study_name", "n_sites", "mixed", "no_value"}
    assert set(got.figures) == {"study_design"} and set(got.tables) == {"cohort", "sites"}


def test_a_selection_can_be_a_list_a_mapping_or_all(tree: Path):
    m = tree / "talks/manifest.yaml"
    def change(raw):
        raw["imports"] = [{
            "from": "../shared/manifest.yaml",          # a file works like its folder
            "variables": ["study_name", {"N": "cohort_size"}],
            "tables": "all",
        }]
    edit(m, change)
    got = resolve(m)
    assert {n: v.remote for n, v in got.variables.items()} == {"study_name": "study_name", "N": "cohort_size"}
    assert set(got.tables) == {"cohort", "sites"} and not got.figures


@pytest.mark.parametrize("change, message", [
    (lambda raw: raw["imports"].append({"from": "../nowhere"}), "doesn't exist"),
    (lambda raw: raw["imports"][0].update(variables=["nope"]), "no variable `nope` there"),
    (lambda raw: raw["imports"][0].update(figures=["nope"]), "no figure `nope` there"),
    (lambda raw: raw["imports"][0].update(tables=["nope"]), "no table `nope` there"),
    (lambda raw: raw["imports"][0].update(variables=["no_value"]), "has no `value`"),
    (lambda raw: raw["imports"][0].update(variables=["talk_count"]), "no variable `talk_count` there"),
    (lambda raw: raw["variables"].update(cohort_size=1), "also defined in this manifest"),
    (lambda raw: raw["imports"].append({"from": "../shared", "variables": ["cohort_size"]}), "already imported"),
    (lambda raw: raw["imports"][0].update(colour="red"), "unknown key"),
    (lambda raw: raw["imports"].append({"variables": "all"}), "needs a `from:`"),
    (lambda raw: raw["imports"].append({"from": "manifest.yaml"}), "this manifest itself"),
])
def test_a_broken_import_is_an_error(tree: Path, change, message: str):
    m = tree / "talks/manifest.yaml"
    edit(m, change)
    with pytest.raises(im.ImportsError, match=message):
        resolve(m)


def test_a_figure_with_no_file_is_an_error(tree: Path):
    shutil.rmtree(tree / "shared/figures/study_design")
    with pytest.raises(im.ImportsError, match="figure `study_design` has no file"):
        resolve(tree / "talks/manifest.yaml")


def test_a_table_with_no_file_is_an_error(tree: Path):
    (tree / "shared/tables/cohort.csv").unlink()
    with pytest.raises(im.ImportsError, match="table `cohort` points at"):
        resolve(tree / "talks/manifest.yaml")


def test_a_manifest_with_a_notice_is_refused_until_allowed(tree: Path):
    edit(tree / "paper/src/manuscript/manifest.yaml",
         lambda raw: raw["metadata"].update(notice="CUI"))
    m = tree / "talks/manifest.yaml"
    with pytest.raises(im.ImportsError, match="carries a notice"):
        resolve(m)
    assert resolve(m, importer_has_notice=True).variables["paper_n"].value == 42
    edit(m, lambda raw: raw["imports"][1].update(allow_notice=True))
    assert resolve(m).variables["paper_n"].value == 42


def test_explicit_formats_win_for_their_target(tree: Path):
    design = tree / "shared/figures/study_design"
    (tree / "shared/print.pdf").write_bytes(b"%PDF-1.4")
    edit(tree / "shared/manifest.yaml",
         lambda raw: raw["figures"]["study_design"].update(formats={"pdf": "print.pdf"}))
    fig = resolve(tree / "talks/manifest.yaml").figures["study_design"]
    assert fig.best(("png", "svg"), "pdf").name == "print.pdf"
    assert fig.best(("svg", "png")) == (design / "study_design.svg").resolve()
    assert fig.best(("gif",)) is None
