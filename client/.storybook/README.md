# Reviewing Galaxy stories

Run `pnpm storybook` from `client/`. The viewport menu has desktop, narrow panel and
mobile sizes for checking layouts by eye; automated tests run each story once, at the
default size, and compare no screenshots. How to write stories, and what makes one fail,
is in the [client README](../README.md#stories-and-play-functions).

## Accessibility

axe checks each story in its final state, after its play, including dialogs and menus
teleported to `body`. It applies WCAG 2.2 A and AA and axe's best practices. The
Accessibility panel lists violations with explanations.

- A play has to wait for its content and leave the state to check visible. An open
  dialog or a validation error that a longer play dismisses needs a story of its own.
- If a component breaks a rule and the fix belongs elsewhere, set
  `parameters: { a11y: { test: "todo" } }` on the affected story and name the rule in a
  comment. **`todo` hides every violation in that story from CI**, not only the named
  one, so remove it once the component is fixed.
- Don't disable rules, exclude parts of the page or set `off` or `manual` to hide a defect.
- axe finds only some problems. Assert keyboard use, focus and names in plays.
