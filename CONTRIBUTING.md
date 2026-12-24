# Contributing to OpenPhotos

Thanks for helping build a private, portable home for personal photos.

## Development

1. Fork and clone the repository.
2. Create a focused branch: `git switch -c feat/short-description`.
3. Run `npm install` and `npm run dev`.
4. Before opening a pull request, run `npm run lint && npm run build`.
5. Changed the Cloudflare Worker in `cloudflare/`? It has its own package: `cd cloudflare && npm ci && npm run typecheck && npm run lint && npm test`. A change to the security headers, the CSP, body limits or routing in `deploy/Caddyfile` needs the same change in `cloudflare/src/` (`policy.ts`, `routing.ts`); `npm run check:csp` and the parity test in `.github/workflows/cloudflare-worker.yml` fail otherwise.

Keep pull requests small, explain the user-facing outcome, and attach before/after captures for interface changes. New dependencies need a short rationale, especially if they affect bundle size or privacy. Every new runtime dependency must also be added to [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md); CI fails if it is missing.

## Adding strings and translations

All user-visible text lives in one catalogue, `src/i18n/locales/en.json`, and is rendered through `react-i18next` with ICU message syntax. Do not put English text directly in a component. Words that only a screen loaded later needs can live in a part of their own, `en.<part>.json`, which that screen adds when it loads (see `src/i18n/ml.ts`), so they do not slow the first screen.

**Adding a string**

1. Pick a key in the namespace of the screen or feature, in lower camel case: `toast.removed`, `viewer.previous`, `storage.notSaved`. Keys are stable identifiers, so do not rename one just to fix wording.
2. Add it to `en.json`, then use it with `const { t } = useTranslation()` and `t('toast.removed')`. Outside React, use `i18n.t(...)` from `src/i18n`.
3. Pass values as arguments, never by concatenation: `t('photo.open', { name })`, so translators can reorder them.
4. For counts, use an ICU plural: `"{count, plural, one {# photo} other {# photos}}"`. Use `{count, number}` for a bare number. Dates and lists go through the helpers in `src/i18n/format.ts` (`formatDate`, `formatNumber`, `formatList`), which use the active locale.
5. Do not write an English word in JSX, `aria-label`, `placeholder` or a toast. A dynamic key such as `t(\`nav.${id}\`)` is fine as long as its prefix matches real keys; the check script verifies that.

**Checking**

- `npm run check:i18n` fails when a key used in `src/` is missing from `en.json`, when a key in `en.json` is unused, or when a message contains the phrase "end-to-end". CI runs it after lint.
- Preview the pseudo-locale in development with `?lng=en-XA` in the URL, or set `localStorage['openphotos.lng'] = 'en-XA'` and reload. Accented, lengthened, bracketed text is a string that was not translated. Any plain English still on screen is hard-coded.

**Adding a language**

1. Copy `src/i18n/locales/en.json` to `src/i18n/locales/<tag>.json`, for example `fr.json`, and translate the values. Keep the keys and ICU placeholders (`{name}`, `{count, plural, ...}`) exactly as they are. Translate the plural categories a language needs (`few`, `many`, and so on); `other` is required.
2. Import it in `src/i18n/index.ts` and add it to `resources` next to `en` (the file is bundled, so it loads without a network request, which the CSP requires). Make `fallbackLng` stay `en` so a missing key falls back to English.
3. Run `npm run check:i18n` and `npm test`, then check the screens in the new language for overflowing text.

`t()` calls are typed against `en.json`, so `npm run typecheck` reports a key that is missing from `en.json`. Community translations are welcome.

## Developer Certificate of Origin

Contributions are accepted under the [Developer Certificate of Origin](https://developercertificate.org/) (DCO), version 1.1. By signing off a commit you certify that you wrote the change or otherwise have the right to submit it under the project's license (AGPL-3.0-or-later). There is no separate contributor license agreement.

Add a sign-off line to each commit with `git commit -s`. Git writes this line, using your configured name and email:

```text
Signed-off-by: Your Name <you@example.com>
```

Pull requests fail CI if any commit in them lacks a `Signed-off-by:` line. To fix a commit you already made:

- For the last commit: `git commit --amend -s`
- For several commits: `git rebase --signoff main` (or `git rebase --signoff <base>`), then force-push your branch with `git push --force-with-lease`.

By participating, you agree to follow the [Code of Conduct](./CODE_OF_CONDUCT.md).
