# Third-party notices

OpenPhotos distributes the runtime dependencies below. Version ranges are the ones declared in the `dependencies` section of `package.json`; exact installed versions are pinned in `package-lock.json`.

| Package | Version range | License | Homepage |
|---|---|---|---|
| `react` | ^19.2.8 | MIT | https://react.dev/ |
| `react-dom` | ^19.2.8 | MIT | https://react.dev/ |

## Fonts

| Font | License | Homepage |
|---|---|---|
| `Manrope` | SIL Open Font License 1.1 | https://fonts.google.com/specimen/Manrope |

The Open Font License 1.1 text is available at https://openfontlicense.org/.

## Not listed

Development-only tools in `devDependencies` (for example Vite, TypeScript, oxlint and the `@types/*` packages) are used to build and check the project. They are not distributed with OpenPhotos and are not listed here.

When a package is added to `dependencies`, add a row above. `scripts/check-notices.mjs` runs in CI and fails if a runtime dependency is missing from this file.
