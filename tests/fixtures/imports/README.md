# The imports contract, as files

One tree, copied unchanged into document-sanity and presentation-sanity
(`tests/fixtures/imports/` in both). The two tools share no code, so this
fixture and `expected.json` are what keep their `imports:` in step:
`tests/test_imports_contract.py` in each repo resolves the same manifests and
must get the same answers. Change it in one repo, copy it to the other.

- `shared/` is neither tool's project: just a `manifest.yaml` with files.
- `paper/` is a document-sanity project whose manuscript imports from
  `shared/` and from `talks/`.
- `talks/` is a presentation-sanity project that imports from `shared/` and
  from the manuscript.
