# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Versions are stored in the root `VERSION` file (semantic versioning:
`MAJOR.MINOR.PATCH`). Tag releases as `vX.Y.Z`, e.g. `v0.1.0`.

## [Unreleased]

## [0.1.1] - 2026-12-14

### Added

- Semantic versioning: the project version now lives in the root
  `VERSION` file as the single source of truth, exposed via
  `recipe.__version__` and the `--version` flag of both CLIs
  (`recipe_search.py --version`, `recipe_query.py --version`).

### Changed

- README: added a Prerequisites section (Windows/cmd, Python 3.12+,
  internet access, optional Git and OpenRouter key) and actualized
  the Setup section around the committed `setup.bat`
  virtual-environment generator (including `--recreate`/`--help`
  variants and the manual equivalent commands).

## [0.1.0] - 2026-12-14

### Added

- Initial public release of SearchRecipeOnWeb.
- Web recipe search with the DDGS metasearch library (Hungarian
  `hu-hu` region by default), JSON-LD-first extraction, and OpenRouter
  LLM fallback when JSON-LD is missing or incomplete.
- Category/list/search pages are followed to individual recipe pages
  so `--count` remains the number of saved recipes.
- Boolean web-search expressions (`&` AND, `|` OR, `!` NOT,
  parentheses, quoted phrases) expanded to DNF engine queries and
  enforced exactly on fetched recipes before saving.
- LLM ingredient structuring and natural-language ranking of the local
  recipe collection.
- `--verbose` output (AI connection URL/model at startup, every AI
  request and token usage) and an end-of-run obtained-recipes list.
- Offline test suite (`tests/test_offline.py`).
- `setup.bat` virtual-environment generator (installs pinned
  `requirements.txt`, including DDGS).
- MIT license, Copyright (c) 1985 - 2026 Attila Gallai.

[Unreleased]: https://github.com/EmbedFan/SearchRecipeOnWeb/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/EmbedFan/SearchRecipeOnWeb/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/EmbedFan/SearchRecipeOnWeb/releases/tag/v0.1.0
