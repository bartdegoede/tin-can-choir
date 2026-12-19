# Tin Can Choir — product identity

## The scenes

Three small pictures. Every page, message, and style choice should feel like
it could sit inside one of them.

1. **The line between houses.** Dusk, early summer. Two kids stretch a
   string between upstairs windows and pull it taut. One talks into a tin
   can; the other presses theirs to an ear. The technology is ridiculous and
   it works. This is the product: addressed notes, carried faithfully,
   answered once.
2. **The union hall sign.** A hand-painted board above a doorway, lettered
   by someone who cared: steady capitals, generous spacing, nothing
   decorative that does not help you read it from across the street. This is
   the typography: plain, confident, legible at a glance.
3. **The porch after supper.** Worn steel railings, a mason jar of
   fireflies, neighbors comparing notes about the day. Warm light, honest
   accounting. This is the board page: what happened, who did it, what it
   cost, readable by lamplight.

Ground all copy in specific scenes like these. Name the kitchen table, the
bus stop, the laundromat bulletin board. Never reach for an abstract noun
when a concrete one will do.

## Palette

A warm dusk, drawn from the scenes. Dark backgrounds carry the page; warm
paper carries the words; firefly amber marks what needs attention.

| Name | Hex | Use |
|---|---|---|
| Dusk | `#221c15` | Page background |
| Porch board | `#2e2620` | Cards, panels, table rows |
| Rail line | `#4a4036` | Borders, dividers |
| Warm paper | `#f3e9d2` | Body text on dark |
| Faded lettering | `#c9b998` | Secondary text on dark |
| Firefly | `#f0b429` | Highlights, unread badges, links |
| Hall red | `#e06c5a` | Failures, errors (never alone: always with words) |
| Porch green | `#9dc08b` | Running/healthy states |
| Worn steel | `#a8a9ad` | Muted labels, capacity notes |

All text pairings clear WCAG AA (4.5:1 for body text). Amber-on-dusk and
paper-on-dusk are the primary pairings; red and green always appear with a
text label, never as color alone.

### Metered lanes

Agents running on remote, metered gateways wear a small hand-painted
`METERED` tag: spaced serif capitals in worn steel, inside a dashed steel
outline, hung very slightly crooked like a paper tag on a nail. Local
subscription lanes never wear it. The tag always sits next to the words
"remote, metered", never as color or shape alone, so the bill is readable
by lamplight too.

## Type

System and freely licensed stacks only. No webfont downloads, no network
requests for type.

- **Headings:** `Georgia, 'Iowan Old Style', 'Times New Roman', serif` —
  the sign painter's capitals. Sentence case, never all caps.
- **Body:** `-apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui,
  sans-serif` — plain and readable at any size.
- **IDs, commands, numbers:** `ui-monospace, SFMono-Regular, Menlo,
  Consolas, monospace` — stable IDs and commands always set in monospace
  so they copy cleanly.

Headings stay short. One idea per heading. Pages open with what the reader
can do, not with what the product is.

## Voice

- Straightforward English. Short sentences. No jargon, no acronyms without
  an explanation, no words like "leverage", "synergy", or "seamless".
- Say what happened and what it costs. "The turn failed: quota. The brief
  is unread again; resume the agent when ready." Not "Something went wrong."
- No mock quotes, no testimonials, no invented users, no artist names, no
  copied art or lyrics.
- No generic launch-page language. The page is a tool with a ledger, not a
  promise. Counts, IDs, and timestamps beat adjectives.
- Credit is specific: name who made what, link it, say what changed. See
  the Prime Radiant credit in the README for the pattern.
- Errors teach the next step. Every failure names its kind, its turn ID,
  and the one command that moves forward.

## How to rename

The product name lives in exactly one place: `choir/identity.py`
(`PRODUCT_NAME`, `COMMAND`, `TAGLINE`). `pyproject.toml` carries the
package name for installation. To rename:

1. Edit `PRODUCT_NAME` (and `COMMAND` / `TAGLINE` if they change too).
2. Update the package name in `pyproject.toml` to match.
3. Search the docs for the old name and replace it (`README.md` and
   `docs/identity.md` are the only files that say it).
4. CSS class names in `choir/board_style.css` (`.board`, `.agent`,
   `.turn`, `.failure`, `.capacity`, `.credit`, `.unread`) describe what
   things are, not the product name, so they do not change.

Nothing else in the codebase may hard-code the name; if you find a spot
that does, move it into `choir/identity.py`.
