# Viewer design

The viewer ([visualizer.py](../skills/harness/scripts/visualizer.py)) is one HTML
page with inline CSS and JavaScript. It loads no fonts, scripts or images from
the network and uses no build step or packages. This note records the design
decisions so later changes stay consistent.

The style came from the
[ui-ux-pro-max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) design
system search (data-dense dashboard, real-time monitoring), adapted to a light
"paper" look in the style of the
[Agens replay](https://agens-harness.github.io/project/replay.html).

## Layout

From top to bottom:

1. **Sticky bar:** brand, mode pill (live, replay or exported replay),
   scope picker, theme switch (system, light, dark) and alerts.
2. **Hero:** program or worklist name, current phase, the attention banner.
3. **Key figures:** five cards (worklist, epics merged, budget left, first pass,
   agents active).
4. **Replay controls:** previous, play or pause, next, speed (1×–8×),
   frame clock, "Back to live", and a scrubber with tick marks for gates, owner
   stops and epic starts.
5. **Team and discussion:** team graph and agent list beside the event feed.
   The graph puts each separate team's root in the first column (the owner,
   else whoever started others) and each agent one column right of whoever
   started or called it. The feed groups events by item and round; events
   without an item sit under "Program" or "Not on the worklist". It has filter
   chips; clicking an agent filters the feed to that agent.
6. **Activity:** one swim lane per agent over time.
7. **Epics and budget, worklist, items and retry budgets, roles and briefs,
   decision trail, M1 verdicts, workspace files.** A file opens in a drawer.

## Tokens

Colors are CSS variables on `:root`. Dark values apply when the system prefers
dark and the user has not chosen light, or when `data-theme="dark"`.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--page` / `--surface` / `--surface-2` | `#f9f9f7` / `#fcfcfb` / `#f0efec` | `#0d0d0d` / `#1a1a19` / `#242422` | background, cards, insets |
| `--ink` / `--ink-2` / `--muted` | `#0b0b0b` / `#52514e` / `#6c6a64` | `#fff` / `#c3c2b7` / `#98968f` | text |
| `--grid` / `--line` / `--edge` | `#e1e0d9` / `#d6d5cd` / `#a9a79e` | `#2c2c2a` / `#3a3a37` / `#5f5e58` | rules, borders, graph edges |
| `--ok` / `--warn` / `--bad` / `--info` / `--vio` | `#11704f` / `#885b00` / `#ae3a0b` / `#1e61b4` / `#4a3aa7` | `#3ccf91` / `#f2b52a` / `#ff8a5c` / `#6aa8f0` / `#9e94ec` | status text (each with a matching `-bg` tint) |
| `--blue` `--green` `--amber` `--orange` `--pink` `--violet` | accent series | same, `--violet` lighter | agent lanes, the top gradient |

Every text token has at least 4.6:1 contrast (WCAG AA) on the page, card and inset
backgrounds in both themes, and status text also on its own `-bg` tint. Status
is never shown by color alone: each status has an icon or a word.

Type: the system UI font at 14 px, `ui-monospace` for code and times, tabular
numbers. Radius 14 px for cards.

## Breakpoints

| Width | Change |
|---|---|
| > 1200 px | team and feed side by side; five key figures in one row |
| ≤ 1200 px | team, feed and activity stack; key figures in rows of 3 and 2 |
| ≤ 900 px | every grid is one column; key figures two per row |
| ≤ 560 px | team graph and its legend hidden (the agent list stays); button labels hidden |
| coarse pointer | controls at least 44 px tall |

At 375 px the page does not scroll sideways; wide tables scroll inside their card.

## Behavior

- **Live:** state arrives over Server-Sent Events, falling back to polling. The
  tab title shows the attention count.
- **Replay:** the server sends every frame once (`/api/replay`); sections that do
  not change between frames are stored once. Playback skips idle gaps. On the
  focused scrubber, arrow keys step one frame, Page Up/Down ten, Home/End jump to
  the ends.
- **Export:** `visualizer.py export --out FILE` embeds the same replay, gzipped,
  in the page with a Content Security Policy that blocks every network request.
  The live-only controls (go live, scope, alerts, workspace files) are hidden.
  The file is private (`0600`) and is refused in, or through a link into,
  `_workspace/`.
- **Alerts:** a new attention item is announced to screen readers and counted in
  the title. Desktop notifications are opt-in and only for items that appear
  after the page loaded.
- **Theme and alerts** choices are kept in `localStorage` (`hk-theme`,
  `hk-alerts`).
- Reduced motion turns off animation. Print hides the controls.

## Rules for changes

- Keep the page self-contained: no external URLs except the SVG namespace (a test
  checks this).
- `PAGE` is a raw string: it must not contain three double quotes in a row. The
  slots `<!--HARNESS_CSP-->` and `__HARNESS_BUNDLE__` must each appear once.
- Render each section through `safe(id, fn)`, which replaces the section with an
  error on failure; never pass it a container that holds controls.
- Class names are page-wide. Check for collisions before adding one (`.bar` is the
  sticky header; lane bars are `.sbar`; epic cards are `.epic-card`).
- Check 1440, 1024, 768 and 375 px in both themes, and an export, after a layout
  change.
