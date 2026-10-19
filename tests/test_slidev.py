from __future__ import annotations

from pathlib import Path

from presentation_sanity import slidev
from presentation_sanity.manifest import load_manifest
from presentation_sanity.project import load_project

from .conftest import deck


def test_build_empties_only_the_decks_output_folder(write, project: Path, monkeypatch) -> None:
    proj = load_project(project)
    output = proj.presentations["talk/v1"].outputs["slides"]
    out = Path(output.out)
    write(
        {
            # The last build of this deck, plus a .git that Vite would keep too.
            "site/talk/v1/slides/index.html": "old",
            "site/talk/v1/slides/assets/index-0ld.js": "stale",
            "site/talk/v1/slides/.git/HEAD": "ref: refs/heads/gh-pages\n",
            # Everything else under site/.
            "site/index.html": "index",
            "site/talk/v1/blog/index.html": "post",
            "site/talk/v2/slides/assets/index-v2.js": "v2",
        }
    )

    commands: list[list[str]] = []
    monkeypatch.setattr(slidev, "_prepare", lambda manifest, output: manifest.root)
    monkeypatch.setattr(slidev.subprocess, "run", lambda cmd, **_: commands.append(cmd))
    slidev.build(proj.manifest, output)

    assert [p.name for p in out.iterdir()] == [".git"]
    assert (out / ".git" / "HEAD").is_file()
    for kept in ("site/index.html", "site/talk/v1/blog/index.html", "site/talk/v2/slides/assets/index-v2.js"):
        assert (project / kept).is_file(), kept
    (cmd,) = commands
    assert cmd[cmd.index("--out") + 1] == str(out.resolve())


def test_empty_out_dir_leaves_folders_it_does_not_own(write, tmp_path: Path) -> None:
    write(
        {
            "subject/manifest.yaml": "outputs:\n  slides:\n    entry: decks/slides.md\n",
            "subject/decks/slides.md": deck("x"),
            "subject/notes.md": "keep\n",
            "elsewhere/keep.txt": "keep\n",
        }
    )
    root = tmp_path / "subject"
    manifest = load_manifest(root)
    output = manifest.outputs["slides"]

    for out in (
        root,                      # the subject itself
        root / "decks",            # holds the deck's entry
        tmp_path,                  # a parent of the subject
        tmp_path / "elsewhere",    # outside the subject
        root / "site" / "slides",  # not built yet
    ):
        assert not slidev.empty_out_dir(manifest, output, out), out
    assert (root / "notes.md").is_file()
    assert (root / "decks" / "slides.md").is_file()
    assert (tmp_path / "elsewhere" / "keep.txt").is_file()
