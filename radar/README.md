# Night-shift radar

A small, key-less research radar that runs on GitHub Actions so it keeps working
while the laptop is closed. It fetches public sources, scores them against
`radar/topics.json`, and commits a digest back to this repository.

## Sources

- arXiv daily RSS: cs.AI, cs.CL, cs.MA (`rss.arxiv.org`) — title + abstract.
- Hacker News via the public Algolia API (`search_by_date`, one query per topic).
- GitHub release Atom feeds for watched repositories.

No API keys, no model calls, no personal data. `GITHUB_TOKEN` is used only to
commit `radar/latest.json`, `radar/index.md`, `radar/state.json` and
`radar/archive/YYYY-MM-DD.json` back to the default branch.

## Run locally

```
python -m unittest discover -s tests -v
python -m radar.radar --out-dir radar --state radar/state.json --lookback-hours 48
```

Output is a single JSON summary line on stdout. The workflow fails when every
source fails to fetch; per-source failures are recorded in `digest.sources` and
`digest.errors` so one dead feed never hides the rest.
