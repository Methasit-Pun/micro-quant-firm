# Micro Quant Firm — SET / Thai Equities

A single-operator quantitative research and execution loop for Thai equities, sized for
~50,000 THB. See [requirement.md](requirement.md) for the original architecture brief this
project is built from.

**Start here:** [docs/PRD.md](docs/PRD.md)

## Documentation map

| Document | What it answers |
|---|---|
| [docs/PRD.md](docs/PRD.md) | What is v1, why, for whom, and how success is measured |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Module boundaries, interfaces, repo layout, CLI surface |
| [docs/DATA-MODEL.md](docs/DATA-MODEL.md) | The bitemporal schema that makes look-ahead bias structurally impossible |
| [docs/VERSIONS.md](docs/VERSIONS.md) | Detailed requirements for every release, v0.1 through v4.0 |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Build order, dependency graph, parallelisation, decision checkpoints |
| [docs/tasks/](docs/tasks/) | One file per task, sized and specced for a developer to pick up cold |

## Status

Planning complete. No code written yet. Next step: [A1 — repo scaffold](docs/tasks/A1-repo-scaffold.md).

## Disclaimer

This is a technical specification, not financial or legal advice. Operating a trading business in
Thailand has SEC Thailand implications. The system as specified is for trading the operator's own
capital only.
