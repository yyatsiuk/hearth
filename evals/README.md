# Evals

The eval set decides whether a change is an improvement. The method is in
`docs/DESIGN.md`, section 11. This file is the reference for case authors.

For head-to-head results, per-page scores, and instructions for adding another reader, see the [four-reader benchmark](reader-comparison/README.md).

## Case files

`evals/cases/<category>.yaml` holds a list of cases.

```yaml
- id: docs-k8s-disruptions          # unique, kebab-case, starts with the category
  url: https://kubernetes.io/docs/concepts/workloads/pods/disruptions/
  category: docs
  expect: ok                        # ok | blocked | login_wall | not_found | error | unsupported
  needles:
    - "An Application Owner can create a PodDisruptionBudget"
  anti_needles:
    - "Edit this page"
  structure:
    min_headings: 8
    min_code_blocks: 0
    min_tables: 0
    links:
      - "https://kubernetes.io/docs/tasks/run-application/configure-pdb/"
  notes: optional free text
```

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | Stable identifier; also the cache file name. |
| `url` | yes | The page to fetch. |
| `category` | yes | One of the categories below. |
| `expect` | yes | The status a correct reader returns. |
| `needles` | for `expect: ok` | Verbatim strings from the main content. All should appear. |
| `anti_needles` | no | Strings from navigation, footers, banners. None should appear. |
| `structure` | no | Minimum counts and links that must survive. |
| `block_kind` | for `expect: blocked` | Expected `BlockInfo.kind`, when it is certain. |
| `aside_is_content` | no | `true` when the page's `<aside>` elements are callouts, examples or quoted posts, so needles may come from them. |

## Writing needles

- Copy them from the rendered page's visible text, not from any tool's output.
- 6 to 14 words each, distinctive, with no dynamic values (counts, dates that change).
- Spread them: the first paragraph, the middle, the last paragraph. Add one from each
  table, one line from a code block, and for a thread the last comment on the page.
- 6 to 10 needles per case. A needle that a correct reader could reasonably omit is a bad
  needle.
- Anti-needles are text a reader should have removed: menu labels, cookie banners, footer
  links, "related articles". Use 3 to 6, and make sure none also occurs in the content.

## Matching

Both sides are normalised before comparison: Unicode NFKC, lower-cased, whitespace
collapsed, Markdown syntax removed (emphasis, backslash escapes, table pipes, and links
reduced to their label with balanced parentheses in the target), typographic quotes and
dashes folded to ASCII.

Two scores come from one needle:

- **recall** asks whether the content is there. It compares with all whitespace removed,
  so a reader is not failed for a space after a link in Japanese text or for
  "Helsinki / Finnland".
- **spacing** asks whether the words are intact. It is the share of found needles that
  also match with whitespace kept (collapsed to single spaces). "ser ializing" and
  "fromfastapiimportFastAPI" lose here.

The reference implementation is `normalise` and `squash` in
`evals/tools/verify_cases.py`. The scorer must use the same two functions.

## Categories

`docs`, `article`, `forum`, `code`, `paper`, `pdf`, `text`, `spa`, `table`, `math`,
`news`, `i18n`, `long`, `protected`, `wall`, `error`.

## Rules

- Public pages only. Nothing that needs an account.
- Prefer pages that change rarely: documentation for a fixed version, archived threads,
  papers, RFCs.
- Captured snapshots and baselines live in `~/.hearth/evals`, never in this repository.
