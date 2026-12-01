"""`presentation-sanity update`: the pin, the lock, the skill, the shared Vue layer."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from presentation_sanity import __version__
from presentation_sanity import init_project as ip
from presentation_sanity import resolved
from presentation_sanity import update as up
from presentation_sanity.cli import main
from presentation_sanity.project import load_project

GIT = '"presentation-sanity{} @ git+https://github.com/yakaboskic/presentation-sanity.git@{}"'
OLD_VITE = "export default { resolve: { alias: { '@project': '..' } } }\n"
FIXTURE = Path(__file__).parent / "fixtures" / "imports"


def pyproject(dep: str) -> str:
    return f'[project]\nname = "talks"\nversion = "0.1.0"\ndependencies = [\n    {dep},\n]\n'


@pytest.fixture(autouse=True)
def released(monkeypatch):
    monkeypatch.setattr(up, "is_release", lambda version=__version__: True)


@pytest.fixture
def talks(write) -> Path:
    """A project from before imports: an old Vite config, no DataTable, an edited component."""
    root = write({
        "pyproject.toml": pyproject(GIT.format("[manim]", "v0.4.0")),
        "manifest.yaml": "metadata:\n  title: T\nvariables:\n  n: 3\n",
        "presentations/a/slides.md": "# a\n",
        "shared/vite.config.ts": OLD_VITE,
        "shared/components/DataValue.vue": "<template><b>mine</b></template>\n",
        ".claude/skills/presentation-sanity/SKILL.md": "old skill\n",
    })
    (root / ".git").mkdir()
    return root


def test_the_pin_moves_and_keeps_its_extra():
    text, what, changed = up.move_pin(pyproject(GIT.format("[manim]", "v0.4.0")), "0.5.0")
    assert changed and what == "v0.4.0 → v0.5.0"
    assert '"presentation-sanity[manim] @ git+https://github.com/yakaboskic/presentation-sanity.git@v0.5.0"' in text
    with pytest.raises(up.UpdateError, match="newer than the 0.5.0"):
        up.move_pin(pyproject(GIT.format("", "v0.9.0")), "0.5.0")


def test_update_adds_what_is_missing_and_lists_what_differs(talks: Path, capsys):
    assert main(["update", "--root", str(talks / "presentations"), "--no-lock"]) == 0
    out = capsys.readouterr().out
    assert f"@v{__version__}" in (talks / "pyproject.toml").read_text()
    assert (talks / ".claude/skills/presentation-sanity/SKILL.md").read_text() != "old skill\n"
    assert not (talks / ".agents").exists()
    # New in the template: added. Different from the template: left, and said.
    assert (talks / "shared/components/DataTable.vue").is_file()
    assert "shared/components/DataTable.vue" in out
    assert (talks / "shared/vite.config.ts").read_text() == OLD_VITE
    assert (talks / "shared/components/DataValue.vue").read_text() == "<template><b>mine</b></template>\n"
    assert "2 file(s) in shared/ differ" in out and "update --shared" in out
    assert "Until then decks can't use `imports:` or `tables:`" in out


def test_shared_takes_the_templates_layer(talks: Path, capsys):
    assert main(["update", "--root", str(talks), "--no-lock", "--shared"]) == 0
    out = capsys.readouterr().out
    assert "shared/ replaced" in out and "shared/vite.config.ts" in out
    assert resolved.ALIAS_MARKER in (talks / "shared/vite.config.ts").read_text()
    assert "<b>mine</b>" not in (talks / "shared/components/DataValue.vue").read_text()
    # Nothing left to do.
    report = up.update_project(talks, lock=False)
    assert not (report.added or report.differs or report.replaced or report.pin_changed)


def test_an_updated_project_can_import(talks: Path):
    shutil.copytree(FIXTURE / "shared", talks.parent / "shared")
    with (talks / "manifest.yaml").open("a") as f:
        f.write("imports:\n  - from: ../shared\n    variables: [cohort_size]\n")
    manifest = load_project(talks).manifest
    with pytest.raises(Exception, match="doesn't point decks at the resolved manifest"):
        resolved.check_slidev_alias(manifest)
    up.update_project(talks, lock=False, shared=True)
    resolved.check_slidev_alias(manifest)
    assert main(["check", "--root", str(talks)]) == 0


def test_dry_run_writes_nothing(talks: Path, capsys):
    before = (talks / "pyproject.toml").read_text()
    assert main(["update", "--root", str(talks), "--dry-run", "--shared"]) == 0
    assert "dry run" in capsys.readouterr().out
    assert (talks / "pyproject.toml").read_text() == before
    assert not (talks / "shared/components/DataTable.vue").exists()
    assert (talks / "shared/vite.config.ts").read_text() == OLD_VITE


def test_a_fresh_project_has_nothing_to_update(tmp_path: Path):
    dest = tmp_path / "fresh"
    ip.create_project(dest, ip.gather_answers(dest, {"title": "F"}, ask=None))
    report = up.update_project(dest, lock=False)
    assert not (report.added or report.differs or report.pin_changed)
    assert report.skill_files == 0 and len(report.skill_dirs) == 2


def test_a_single_deck_repository_keeps_its_own_layer(write):
    root = write({
        "pyproject.toml": pyproject(GIT.format("", "v0.4.0")),
        "manifest.yaml": "metadata: {}\n",
        "slides.md": "# deck\n",
    })
    report = up.update_project(root, lock=False)
    assert report.pin_changed and not report.added
    assert any("single-deck" in n for n in report.notes)
    assert not (root / "shared").exists()
