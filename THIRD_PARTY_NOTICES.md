# Third-party notices

OpenPhotos distributes the runtime dependencies below. Version ranges are the ones declared in the `dependencies` section of `package.json`; exact installed versions are pinned in `package-lock.json`.

| Package | Version range | License | Homepage |
|---|---|---|---|
| `react` | ^19.2.8 | MIT | https://react.dev/ |
| `react-dom` | ^19.2.8 | MIT | https://react.dev/ |
| `react-router` | ^8.5.5 | MIT | https://github.com/remix-run/react-router |
| `i18next` | ^27.2.16 | MIT | https://www.i18next.com |
| `react-i18next` | ^18.0.4 | MIT | https://www.i18next.com/react |
| `i18next-icu` | ^2.7.1 | MIT | https://github.com/i18next/i18next-icu |
| `intl-messageformat` | ^12.2.2 | BSD-3-Clause | https://github.com/formatjs/formatjs |
| `@fontsource-variable/manrope` | ^5.3.2 | OFL-1.1 (SIL Open Font License 1.1) | https://fontsource.org/fonts/manrope |

## Server (Python)

Runtime dependencies added in `server/pyproject.toml` for the object-storage adapters (the server's other runtime dependencies are listed in `server/pyproject.toml`; exact versions are pinned in `server/uv.lock`).

| Package | Version range | License | Homepage |
|---|---|---|---|
| `aiobotocore` | >=3.10,<4 | Apache-2.0 | https://github.com/aio-libs/aiobotocore |

`aiobotocore` brings `botocore`, `aiohttp` and `aioitertools` (Apache-2.0, Apache-2.0 and MIT). `moto` is a development-only test dependency and is not distributed.

## Fonts

| Font | License | Homepage |
|---|---|---|
| `Manrope` (via `@fontsource-variable/manrope`, self-hosted) | SIL Open Font License 1.1 | https://fonts.google.com/specimen/Manrope |

The Open Font License 1.1 text is available at https://openfontlicense.org/. The font files are copied from the `@fontsource-variable/manrope` package, which carries the Manrope Project's copyright notice (2019 The Manrope Project Authors).

## Server (Python)

Runtime dependencies of the self-hosted server, declared in `server/pyproject.toml` (`dependencies`); exact versions are pinned in `server/uv.lock`. Transitive dependencies of these packages (for example Starlette and Pydantic) are not yet listed one by one; the generated license bundle planned for the server image (OP-021) is meant to cover them. The `argon2-cffi` chain is listed in full because it was added for accounts (OP-011), and `cryptography` is listed with what its wheels bundle because it was added for encryption at rest (OP-018).

| Package | License | Homepage |
|---|---|---|
| `fastapi` | MIT | https://fastapi.tiangolo.com/ |
| `uvicorn` | BSD-3-Clause | https://www.uvicorn.org/ |
| `pydantic-settings` | MIT | https://github.com/pydantic/pydantic-settings |
| `sqlalchemy` | MIT | https://www.sqlalchemy.org/ |
| `psycopg` | LGPL-3.0-only (used as a library, unmodified) | https://www.psycopg.org/ |
| `alembic` | MIT | https://alembic.sqlalchemy.org/ |
| `argon2-cffi` | MIT | https://argon2-cffi.readthedocs.io/ |
| `argon2-cffi-bindings` (dependency of `argon2-cffi`; bundles the Argon2 reference implementation, CC0-1.0 or Apache-2.0, verify) | MIT | https://github.com/hynek/argon2-cffi-bindings |
| `cryptography` (AES-256-GCM and HKDF for encryption at rest; its binary wheels statically link OpenSSL, Apache-2.0) | Apache-2.0 OR BSD-3-Clause | https://cryptography.io/ |
| `cffi` (dependency of `argon2-cffi-bindings` and `cryptography`) | MIT-0 | https://cffi.readthedocs.io/ |
| `pycparser` (dependency of `cffi`) | BSD-3-Clause | https://github.com/eliben/pycparser |

Development-only tools in the `dev` dependency group (pytest, ruff, pyright, httpx) are not distributed and are not listed.

## Not listed

Development-only tools in `devDependencies` (for example Vite, TypeScript, oxlint and the `@types/*` packages) are used to build and check the project. They are not distributed with OpenPhotos and are not listed here.

When a package is added to `dependencies`, add a row above. `scripts/check-notices.mjs` runs in CI and fails if a runtime dependency is missing from this file.
