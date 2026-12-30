# Instructions for coding agents

Read [CONTRIBUTING.md](CONTRIBUTING.md) first.

## Making changes

- Stay within the task. Report other problems without fixing them.
- Search for existing code that does the same job before adding any.
- Ask before adding or removing a feature, option or public name.
- Extend an existing test before adding a new one, and check that it fails without the change it covers.
- Test public behaviour and error codes. Avoid tests of private names or message wording.
- Prefer a rule that is correct by construction to a set of string heuristics.
- Do not loosen a tolerance, lower a gate or change an expected answer to make a check pass. If an expected answer was wrong, explain why in the pull request.
- Report which checks ran, their results, and any that did not run.
- Do not commit credentials, private repository names, internal links or links to AI coding sessions. The repository is public.

## Matching changes

- Compare results before and after for exact names, one- and two-letter typos, abbreviations, names in capitals, and names missing from the catalogue.
- Test resolvers with one domain and with several. `_core/engine/multi_runner.py` merges results across domains.
- Test `resolve`, `bulk`, `parse`, `suggest` and `snap` separately, because their rules differ.

## Writing

These rules apply to docs, docstrings, comments, commit messages and pull requests.

- Write short, literal sentences. Leave out justification the reader does not need.
- Avoid metaphors, slogans, marketing words, "not X but Y" constructions, em dashes and emoji.
- Describe the current code. Put history in the changelog.
- Comment only where the code cannot show the reason.
- Use British spelling with -ize endings, and sentence case in headings.
