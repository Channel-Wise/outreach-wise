# Outreach Wise design guide

How the UI looks and behaves, and why. Each choice below names the standard it follows, so a
new page or component can be checked against it. The tokens live in
[`outreach_wise/static/style.css`](outreach_wise/static/style.css). Change them there, and keep
this file in step.

**In one line:** a quiet, dense, neutral work tool. Color carries meaning (status, the one primary
action), not decoration. Every page is server-rendered and works without JavaScript; scripts
only make it faster.

---

## 1. Principles

| Principle | What it means here | Standard / reference |
|---|---|---|
| Content first | Channel Wise's calm dark ground, neutral grey text, one blue for action; no gradients or illustrations in the app. | Channel Wise DESIGN.md; Linear (via styles.refero.design) |
| Progressive enhancement | Forms post and pages render without JS. JS adds instant feedback (e.g. the column picker hides columns at once and saves in the background). | GOV.UK Service Manual, "Building a resilient frontend" |
| One primary action per view | At most one `.btn.primary` in a region; the rest are default or ghost buttons. | Material 3 & Apple HIG button hierarchy |
| Safe by default | Destructive actions are red, need a confirm dialog that names the consequence, and use the verb ("Delete", not "OK"). | Nielsen heuristic #5, error prevention |
| Say what happens | Copy describes the result ("Saved", "3 selected on this page"), in sentence case. | Microsoft & Google writing style guides |

## 2. Color

**The theme is Channel Wise's.** Outreach Wise uses the same tokens as the Channel Wise app
(`channel-wise/static/css/theme.css`, default `dark` palette; see `channel-wise/DESIGN.md`), so
the two products look like one family. `style.css` has the same three layers:

- **Layer 0, palette:** six role slots, copied as is: ink `#262B40` (ground), line `#2C444C`,
  accent `#0474C4`, accent pressed `#06457F`, text high `#DCE2EA`, text mid `#8D97A8`, plus the
  status hues (`#177C5F`, `#D9A441`, `#E5544B`) and the solved tints.
- **Layer 1, semantic tokens:** surfaces, lines, text levels, primary, status text, built with
  the same `color-mix()` formulas as Channel Wise.
- **Layer 2, this app's names:** `--bg`, `--surface`, `--accent`, `--good` and so on, mapped
  onto layer 1 so components did not change.

To follow a Channel Wise palette change, copy the new layer-0 values; everything else follows.
Never hard-code a hex value in a component; add a token instead.

| Token (this app) | Channel Wise token | Value | Use |
|---|---|---|---|
| `--bg` | `--surface-base` | ink 45% toward black | Page and sidebar |
| `--surface` | `--surface` | ink 66% | Cards, tables, inputs |
| `--surface-2` | `--surface-raised` | ink 80% | Hover, pressed/open buttons, code |
| `--border-faint` / `--border` / `--border-strong` | `--border-faint` / `--border` / `--border-strong` | from `#2C444C` | Row hairlines / cards, controls / hover edges |
| `--text` / `--text-2` / `--muted` / `--faint` | `--text` / `--text-soft` / `--text-muted` / `--text-faint` | from `#DCE2EA`, `#8D97A8` | Headings / body / labels / meta |
| `--accent` | `--primary` | `#0474C4` | Primary button fill, focus, selection, checkboxes |
| `--accent-text` | `--primary-text` | `#5EA0DA` | Links and blue text (plain accent is only 3.8:1 on the page) |
| `--accent-soft` | `--primary-tint` | `#0F2134` | Active nav item, selected rows, chips |
| `--good` `--warn` `--bad` (+ `-soft`) | `--positive-text` … `-tint` | | Status text on status tints |
| `--bad-fill` | `--negative` | `#E5544B` | The rare solid red: LIVE badge, error toast |
| `--series-1`, `--cat-1…8` | (chart set) | series 1 is the accent | Charts and A/B variants; status hues are not reused as series |

Rules:
- **Two palettes, the same pair as Channel Wise's dark/light toggle:** `dark` (default) and the
  light theme `neutral_elegance` (cream `#FFDBBB` ground, brown `#664930` accent). Only layer 0
  changes, under `:root[data-mode="light"]`, including `--p-depth` / `--p-lift` so surfaces and
  text run the other way. **Settings → Appearance** picks Dark, Light or Match system; the choice
  is stored server-side and applies to every page, including sign-in and unsubscribe. "Match
  system" is resolved by a small script in `<head>` (`theme_head()` in `_macros.html`) before the
  first paint, and follows the OS live. `color-scheme` follows the palette.
- Chart hues have a deeper set for the light palette so they read on cream.
- **The accent is for action, links and selection** (blue in dark, brown in light). Body text is neutral grey for that reason.
- **Contrast:** body text ≥ 4.5:1, UI parts ≥ 3:1. *WCAG 2.2 SC 1.4.3 and 1.4.11.* Links use
  `--accent-text`, never `--accent`, for that reason.
- **Color is never the only signal.** Status badges carry a word. *WCAG 1.4.1.*
- **Elevation by hairline, then shadow.** Cards are a surface step plus a 1px border, no shadow.
  Only floating layers (popovers, menus, dialogs, toasts, the row panel) get `--shadow-md/lg`.
- **Danger is a tint:** destructive buttons are `--bad-soft` with a red hairline and red text,
  turning solid on hover, like Channel Wise's `.button--danger`.

## 3. Typography

Channel Wise's type: system neo-grotesques, nothing downloaded (`--font-sans`, `--font-display`
for headings, `--font-mono`), with optical sizing and antialiasing on.

| Role | Size / weight | Token |
|---|---|---|
| Page title (`h1`), headline numbers | 28px / 600, line-height 1.18 | `--text-4xl` |
| Section title | 22px / 600 | `--text-3xl` |
| Card title | 18px / 600 | `--text-xl` |
| Body, table rows, buttons, card headings (`h2`, `h3`) | 15px, line-height 1.5 | `--text-md` |
| Secondary text, labels, small buttons, code | 13px | `--text-sm` |
| Meta, caps labels (table headers, stat labels) | 12px / 600, UPPERCASE, `.04em` | `--text-xs`, `--tracking-caps` |

Rules:
- **Three weights only:** 400 text, 500 emphasis, 600 headings. No 650/700.
- Nothing smaller than 12px.
- Line length for prose: 60–80 characters. *Butterick's Practical Typography.*
- Numbers in tables and stats use `font-variant-numeric: tabular-nums`.
- Sentence case everywhere except caps labels.

## 4. Spacing, size and shape

- **4px grid.** Spacing values are multiples of 4, with 6px allowed for chips and badges.
  (Channel Wise's proposed `--space-*` scale.)
- **Radii (Channel Wise shapes):** `--shape-sm` 5px badges and small marks, `--shape-md` 6px buttons,
  inputs, nav items, menu rows; `--shape-lg` 8px cards, popovers, dialogs (`--radius`);
  `--shape-xl` 12px for large floating panels; `--shape-pill` for pills. Nested corners get
  smaller than their container.
- **Control heights:** buttons 40px (`.btn`), 32px small (`.btn.sm`), inputs ~40px, nav items
  38px; the same as Channel Wise's `.button` and `.app-nav a`.
- **App shell:** sidebar 272px on the page color with a hairline edge; active nav item is the
  accent tint with a 3px accent bar on the left and an accent icon. Content max width 1460px,
  padding 30px 32px. Page head: title and one primary action, 28px below.
- **Targets:** at least 24×24px. *WCAG 2.2 SC 2.5.8.* Aim for 44×44px on touch.

## 5. Motion

Short and functional. Motion shows *where something came from*, never just decorates.
*Material 3 motion, Apple HIG motion.*

| Interaction | Duration | Easing |
|---|---|---|
| Popover / menu enter | 160–200ms | `cubic-bezier(0.16, 1, 0.3, 1)` (ease-out expo); fade + 4px slide + 0.98 scale from the trigger edge |
| Popover exit | instant or ≤120ms | ease-in |
| Hover / color changes | 100–150ms | ease |
| Content appearing (e.g. a column shown) | ~200ms | ease-out, opacity only |
| Table rows entering (page load, after a sort) | 320ms, 14ms stagger on the first 12 rows | `cubic-bezier(0.16, 1, 0.3, 1)`; fade + 6px rise |
| Row hover / selection background | 150ms | ease |
| Options opening under a radio (inbox picker) | 200ms | ease-out; fade + 4px drop, only after a click |
| Checkbox ticked | 220ms | spring `cubic-bezier(0.34, 1.56, 0.64, 1)`, scale to 1.18 and back |
| Sort arrow turning over | 250ms | ease-out expo |
| Waiting on the server (re-sort) | 1.2s loop | linear shimmer on the header, rows dimmed to 50% |
| Details panel in / out | 320ms / 180ms | ease-out expo / ease-in; 32px slide from the right + fade |
| Stepping to the next/previous row in the panel | 240ms | values slide 10px in from the direction moved |
| Dialogs | ≤250ms | ease-out |

The table motion follows idioms from motionsites.ai's own CSS (fade-up entrance, ease-out-expo
slides, a loading shimmer, 150ms background transitions, all off under reduced motion), scaled
down for a dense data tool: smaller distances, shorter durations, and a stagger capped so a
50-row page still settles in under half a second.

Rules:
- Animate only `opacity` and `transform`. Never animate `width`, `height` or table layout.
- `prefers-reduced-motion: reduce` turns slides and scales into a plain opacity fade, and removes
  non-essential motion. *WCAG 2.3.3 Animation from Interactions.*
- Nothing loops or moves on its own except loading indicators.

## 6. Components

### Buttons
- Variants: default (bordered), `.primary` (filled accent), `.ghost` (text-like), `.danger`
  (filled red, only inside confirm dialogs), `.ghost.danger-text` (red text for "Delete" in toolbars).
- Label: verb first ("Sync sheets", "Add to list"). Icon on the left, 16px.
- Disabled buttons stay visible at 50% opacity, and nearby text says why (the bulk bar says
  "Select leads to…").

### Forms
- Label above the field, hint below in `--muted`. *Baymard Institute & Nielsen Norman Group:
  top-aligned labels are scanned fastest.*
- Errors are shown next to the field and in the flash message, in words, with how to fix them.
- Focus ring: 2px `--accent` outline with 1px offset on every interactive element, never removed.
  *WCAG 2.4.7 Focus Visible, 2.4.11 Focus Not Obscured.*

- **"All or only some" choices** (the campaign inbox picker, `inbox_picker()` in `_macros.html`):
  two radio rows in one bordered box, and the second opens its checkbox list inside the same box.
  The chosen scope gets `--accent-soft`; ticked items only get their checkbox, so the two levels
  stay distinct. A summary line says what the choice amounts to ("2 of 3 chosen · up to 80/day").
  Items that can't be used right now stay selectable and carry a badge. *GitHub's "All
  repositories / Only select repositories"; GOV.UK radios (conditional reveal).*

### Tables
*References: Nielsen Norman Group "Data Tables: Four Major User Tasks"; Material data tables;
Carbon data table.*
- Left-align text, right-align numbers (`.num`), headers aligned with their data.
- Row padding 9px × 12px (comfortable density). Hover row tint for tracking across wide rows.
- Truncate long cells with an ellipsis and put the full value in `title`.
- **Wide tables scroll sideways inside `.table-wrap`**; the identifying column (select box + email
  on Leads) stays sticky on the left, with a soft edge shadow once scrolled.
- **Column visibility** ("Columns" picker): one shared component for every data table (Leads
  page, a campaign's "Add leads" picker and "In this campaign", and the sent-emails log). It lives in
  [`columns.py`](outreach_wise/columns.py) (state), [`_columns.html`](outreach_wise/templates/_columns.html)
  (markup), [`columns.js`](outreach_wise/static/columns.js) (behavior) and the "column picker"
  section of `style.css`. A new lead table gets `class="lead-table"`, an `id`, `data-col` on its
  cells, and a `columns.picker(...)` call; it doesn't build its own picker.
  - The trigger shows `shown/total` so users know fields are hidden.
  - Every available field is listed with its template variable, grouped into "Lead fields" and
    "Details". A filter box appears when there are more than 7 fields.
  - Bulk actions: Show all, Hide all, Reset (back to the defaults).
  - Changes apply instantly and save automatically. Choices are kept per scope: one is shared
    by all lead tables, so showing a field in one shows it everywhere (the emails log has its
    own, where lead fields start hidden); columns nobody chose fall back to each table's
    default (the first four fields and every built-in column). Without JS, a Save button posts
    the same form.
  - Cells are hidden by a generated stylesheet, not markup, so rows drawn later by JS obey it.
  - The identifying column (Email) cannot be hidden.
- **One module for every table:** [`tables.py`](outreach_wise/tables.py) (server side),
  [`_tables.html`](outreach_wise/templates/_tables.html) (markup helpers),
  [`tables.js`](outreach_wise/static/tables.js) (loaded on every page) and the "data tables"
  sections of `style.css`. A new `<table class="table">` with a `<thead>` gets sorting and row
  details with no extra code. Opt-outs: `data-sort="off"`, `data-details="off"` on the table,
  `data-nosort` on a header; `data-sort="<value>"` on a cell gives a sortable value (ISO dates).
- **Sorting:** click a header to sort; click again to flip. The arrow shows on hover and points
  the way the column is sorted; `aria-sort` is set on the header. Numbers sort by value
  ("1,200" < "3810"), text naturally, and blank cells go last in both directions. Paginated
  tables (Leads, Emails, Activity) sort on the server through links (`th()` in `_tables.html`),
  so the whole list is sorted and it works without JS; every other table sorts in the page.
  The arrow uses the separate `rotate` and `translate` properties so hover never cancels the
  direction.
- **Row details:** click a row's plain area (or its ⤢ button in the last column) to open a side
  panel listing every column of that row, including columns hidden from the table (tagged "not
  in table"), with full untruncated values, a copy button per value, ↑/↓ (or j/k) to step
  through rows in their current order, and the row's main page as the action ("Open lead").
  A side panel rather than a centered modal: it keeps the table in view, and stepping row by
  row reads like a list. Tables where a row click already means something (the campaign's
  "Add leads" picker selects) open details from the button only.
- **Row states:** every cell paints the row's single `--row-bg`, so hover and selection always
  cover the whole row, sticky columns included. Selected rows use `--accent-soft` with a 3px
  accent bar on the left; hovering a selected row deepens it (`--accent-soft-hover`).
- Pagination below the table; bulk actions in a bar above it that says what's selected.
- Empty state: a heading saying what's empty plus the next step as a link.

### Popovers and menus
- Built on `<details>/<summary>` so they open without JS. JS adds: close on `Esc` and on outside
  click, focus moves into the popover on open and back to the trigger on `Esc`.
  *WAI-ARIA Authoring Practices, Disclosure pattern.*
- Anchored to the trigger's edge, `max-width: calc(100vw - 32px)` so it never runs off a phone
  screen, scrolls inside when tall (`max-height: 70vh`).
- Structure: header (title + context) → optional filter → sections with overline labels → footer
  with secondary action left, status/primary action right.

### Dialogs
- Native `<dialog>` with `showModal()` (focus trap and `Esc` for free). Used for confirmations via
  `window.ask()`. Never `window.confirm()` (some embedded browsers block it).
- The confirm button names the action and is red for destructive ones; Cancel is always present.

### Badges, pills and banners
- Badges = state of a thing (status). Pills = filters with counts. Banners = state of the page or
  app (dry run, live, paused). Flash messages = result of the last action.

### Feedback and status
- Every action gives feedback within 100ms (state change) and says when it's done ("Saved").
  *Nielsen's response-time limits: 0.1s / 1s / 10s.*
- Live status text uses `aria-live="polite"`.

## 7. Layout and responsiveness

- Sidebar navigation + content area; content collapses under 860px.
- Toolbars wrap (`flex-wrap`) instead of overflowing. No horizontal page scroll at 320px width
  except inside `.table-wrap`. *WCAG 1.4.10 Reflow.*
- Side gutter at least 16px on phones.

## 8. Accessibility checklist for new UI

- [ ] Works with keyboard only (Tab, Shift+Tab, Enter, Space, Esc); focus order follows the layout.
- [ ] Every input has a visible label or an `aria-label`; icon-only buttons have `aria-label`.
- [ ] Contrast meets 4.5:1 (text) and 3:1 (UI parts) in **both** light and dark mode.
- [ ] Nothing relies on color alone, hover alone, or motion alone.
- [ ] Targets ≥ 24×24px.
- [ ] Works with JavaScript disabled (degraded is fine, broken is not).
- [ ] Respects `prefers-reduced-motion` and `prefers-color-scheme`.

## 9. Sources

- WCAG 2.2: https://www.w3.org/TR/WCAG22/
- WAI-ARIA Authoring Practices: https://www.w3.org/WAI/ARIA/apg/
- Material Design 3: https://m3.material.io/
- Apple Human Interface Guidelines: https://developer.apple.com/design/human-interface-guidelines/
- IBM Carbon (data tables): https://carbondesignsystem.com/components/data-table/usage/
- Nielsen Norman Group: https://www.nngroup.com/
- Style references (Linear, Vercel tokens): https://styles.refero.design
- Motion references (landing-page motion; used only as inspiration): https://motionsites.ai
