# Third-party notices

Kahiye is licensed under Apache-2.0 (`LICENSE`). This repository vendors one third-party data file. Every
other dependency is declared in a lockfile (`server/uv.lock`, `web/yarn.lock`) and installed from its
registry under its own licence.

## Vendored

| Path | Source | Licence |
|---|---|---|
| `server/src/kahiye/auth/data/common-passwords.txt.gz` | SecLists, `Passwords/Common-Credentials/10-million-password-list-top-100000.txt` at commit `2d5dc75` (derivation in `server/src/kahiye/auth/data/README.md`) | MIT, Copyright (c) 2018 Daniel Miessler; full text in `server/src/kahiye/auth/data/LICENSE.SecLists` |

## Dependencies that need attention

Python licences come from installed package metadata (2026-11-29). Most dependencies are MIT, BSD,
Apache-2.0, ISC or PSF. The rest are listed below.

| Package | Licence | Notes |
|---|---|---|
| `sarvamai` (pulled in by `pipecat-ai[sarvam]`; Sarvam STT and TTS) | **None declared.** The PyPI metadata has no licence field or classifier, the wheel has no licence file, and the repository it names (`github.com/sarvamai/sarvam-python-sdk`) is not public. | This repository does not vendor or modify it; `uv sync` installs it from PyPI under Sarvam's terms. Container images built from `server/Dockerfile` do contain it, so do not publish those images until Sarvam confirms a redistribution licence. Source builds are not affected. |
| `psycopg`, `psycopg-binary`, `psycopg-pool` | LGPL-3.0-only | Used unmodified as a dynamically loaded library. |
| `soxr` | LGPL-2.1-or-later | Same as above. |
| `num2words` | LGPL | Same as above. |
| `av` (PyAV) | BSD-3-Clause | Its wheels bundle LGPL builds of FFmpeg and codec libraries. Keep their notices in any published image. |
| `certifi`, `hypothesis` (a test dependency) | MPL-2.0 | Used unmodified. |
| `pillow` | MIT-CMU | Overridden to 13.0.0 for security fixes; see `[tool.uv]` in `server/pyproject.toml`. |

## Development-only images

`compose.dev.yml` runs `pgsty/minio` and `pgsty/mc`. MinIO is AGPL-3.0. They are used only for local
development and CI and are never shipped in a Kahiye image.
