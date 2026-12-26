# Galaxy

## Pull requests

- Start the pull request body from `.github/pull_request_template.md`. `gh pr create --body` and
  `--body-file` bypass the template, so include its sections explicitly.
- Keep the "How to test the changes?" section and tick the options that apply.
- Keep the "License" section with its box ticked.
- Delete the "First contribution to Galaxy?" section, unless this is the author's first contribution.
  In that case ask the author to fill it in, in their own words.
- For first contributions CI checks the "First contribution to Galaxy?" and "How to test the changes?"
  sections. It skips drafts, so a gap there only fails once the pull request is marked ready for review.
