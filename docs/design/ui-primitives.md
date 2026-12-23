# Design tokens and UI primitives

The design system is the existing one ([decision Q18](../product-plan/11-decisions.md)): a warm paper palette, Manrope and a soft, utilitarian tone. OP-009 gave it names and reusable parts; it did not change how anything looks.

## Where things live

| Path | Holds |
|---|---|
| `src/styles/tokens.css` | Every token. The only file with raw colour values. |
| `src/styles/base.css` | Reset, element defaults, the focus ring, `.sr-only`, keyframes, reduced motion |
| `src/styles/layout.css` | Shell, content column, page headings |
| `src/ui/*.tsx`, `src/ui/*.css` | Primitives, each with its CSS and a test |
| `src/components/*.css` | CSS of app components, next to the component |
| `src/styles/index.css` | The import list. Its order is the cascade order: tokens, base, ui, layout, components. Keep it. |

## Tokens

Components read tokens and do not repeat values a token covers.

| Group | Names |
|---|---|
| Colour | `--color-paper`, `-paper-2`, `-paper-3`, `-ink`, `-muted`, `-rule`, `-accent`, `-accent-ink`, `-coral`, `-focus`, `-white`, `-danger` |
| Type | `--font-body`; `--text-2xs` .7rem, `-xs` .72, `-sm` .78, `-md` .82, `-base` .9, `-lg` 1.05, `-xl` 1.5, `-2xl` 1.7, `-display` (fluid); `--font-weight-semibold`, `-bold`; `--line-height-tight`, `-body`; `--tracking-eyebrow`, `-display` |
| Space | `--space-1` .25rem, `-2` .5, `-3` .75, `-4` 1, `-5` 1.25, `-6` 1.5, `-8` 2, `-10` 2.5, `-12` 3 |
| Shape | `--radius-sm` 8px, `-md` 12px, `-pill`, `-round` |
| Elevation | `--shadow-soft` |
| Motion | `--ease-out`; `--duration-fast` .18s, `-base` .3s, `-slow` .4s, `-reveal` .45s. Under `prefers-reduced-motion` the durations collapse and `base.css` stops animation. |
| Layers | `--z-selection` 9, `-topbar` 10, `-sidebar` 20, `-tabbar` 30, `-popover` 40, `-dialog` 50, `-toast` 60 |
| Interaction | `--target-min` 44px, `--focus-ring-width`, `-offset`, `-color` |
| Layout | `--sidebar-width`, `--topbar-height`. Breakpoints are 40rem, 60rem and 90rem (custom properties cannot be used in media queries). |

Spacing and type tokens are used by the new primitives and by the split stylesheets wherever a value matched exactly. A few older literals (for example `0.7rem`, `0.55rem`) have no token because mapping them would move pixels.

### Dark set

`:root[data-theme='dark']` in `tokens.css` is the dark colour set. `public/theme.js` sets `data-theme` before the first paint, from the choice on the Account page or the device; `src/styles/dark.css` holds the few rules a token cannot express. `src/styles/tokens.test.ts` computes WCAG contrast from the real values for both sets: 4.5:1 for text pairs, 3:1 for focus and control edges. Add a pair there when you add a new foreground/background combination.

## Primitives

All are in `src/ui/`. Strings are props, translated by the caller; the one built-in string is the chip remove label (`chip.remove`).

| Primitive | Use | Notes |
|---|---|---|
| `Button` | Any action. `variant`: `primary`, `secondary` (default), `ghost`, `danger`. `size`: `md` (44px), `lg` (48px). | `type="button"` by default. Pass `iconOnly` with an `aria-label`; the type rejects an icon-only button without one. |
| `IconButton` | A button with only an icon. | `aria-label` is required by the type. Ghost by default. |
| `Toggle` | A setting that applies at once. | `role="switch"`, `aria-checked`. Space and Enter. `hideLabel` keeps the name for assistive technology. |
| `SegmentedControl` | One of a few views or modes (the view switcher). | `radiogroup` of `radio` buttons, one tab stop, arrows move selection and focus and wrap, Home and End. `hideLabels` for icon-only on narrow screens. |
| `Chip` | A removable tag such as an active filter. | The remove button is named `Remove <label>`. Its hit area reaches 44px. |
| `Popover` | A floating panel from a button (facet pickers). | Esc closes and returns focus, a press outside closes, focus leaving closes. Panel sits below the button with CSS only; use `align="end"` at the right edge. No collision flipping yet. |
| `Menu` | A button that opens a list of actions or choices. | Built on `Popover`. Roving focus, arrows, Home, End, type-ahead, Esc, Tab closes, focus returns to the button. `checked` items become `menuitemradio`. |
| `Dialog` | A modal. | Native `<dialog>` with `showModal()`: focus trap, inert background, top layer. Focus returns to the opener. The photo viewer uses it with `surface="none"`. |
| `VisuallyHidden` | Text for assistive technology only. | Uses `.sr-only`. |

Toasts remain `src/components/Toast.tsx` (`role="status"`), styled with tokens.

Every interactive primitive has a 44px minimum target and takes its focus ring from the global `:focus-visible` rule, which reads `--focus-ring-*`. Do not restyle the ring in a component.

## Visual regression tests

`e2e/visual.spec.ts` screenshots the main screens on Chromium only: empty Photos, Photos with two images, the open viewer, Albums, and Photos and empty Photos at 375px. A change that moves pixels fails the test.

- Baselines are in `e2e/visual.spec.ts-snapshots/`, one set per platform (`-chromium-win32.png`, `-chromium-linux.png`). Fonts and anti-aliasing differ by operating system, so a platform only compares against its own set.
- On a developer machine, a platform with no baseline skips the tests with a message (another platform's images would only produce noise). In CI (`CI` is set) a missing baseline fails, so the Linux set cannot be forgotten.
- If you change the look on purpose, update the baselines on each platform you can, and review the images in the PR: `npx playwright test e2e/visual.spec.ts --project=chromium --update-snapshots`. For Linux, take the actual images from the CI artifact.
- The viewer's date line is masked because it shows the file's modified time.
