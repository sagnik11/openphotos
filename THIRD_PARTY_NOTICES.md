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

## Fonts

| Font | License | Homepage |
|---|---|---|
| `Manrope` (via `@fontsource-variable/manrope`, self-hosted) | SIL Open Font License 1.1 | https://fonts.google.com/specimen/Manrope |

The Open Font License 1.1 text is available at https://openfontlicense.org/. The font files are copied from the `@fontsource-variable/manrope` package, which carries the Manrope Project's copyright notice (2019 The Manrope Project Authors).

## Not listed

Development-only tools in `devDependencies` (for example Vite, TypeScript, oxlint and the `@types/*` packages) are used to build and check the project. They are not distributed with OpenPhotos and are not listed here.

When a package is added to `dependencies`, add a row above. `scripts/check-notices.mjs` runs in CI and fails if a runtime dependency is missing from this file.
