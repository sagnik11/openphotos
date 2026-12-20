# Contributing to OpenPhotos

Thanks for helping build a private, portable home for personal photos.

## Development

1. Fork and clone the repository.
2. Create a focused branch: `git switch -c feat/short-description`.
3. Run `npm install` and `npm run dev`.
4. Before opening a pull request, run `npm run lint && npm run build`.

Keep pull requests small, explain the user-facing outcome, and attach before/after captures for interface changes. New dependencies need a short rationale, especially if they affect bundle size or privacy. Every new runtime dependency must also be added to [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md); CI fails if it is missing.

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
