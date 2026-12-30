# Architecture

This document records the intended boundaries of Dornkirk. It describes direction, not a
commitment to create every package before there is code to put in it.

## Principles

- **The engine is authoritative.** The LLM interprets requests and explains results. It
  does not calculate scores, standings, ratings, or pairings, and it does not write
  tournament data directly.
- **The engine does not require an LLM.** Pairing tests, simulations, and reports run
  against the application layer without a model provider.
- **A tournament is a local record.** Each tournament is stored in one SQLite database
  file that can be copied, archived, and inspected independently.
- **Changes are explicit and attributable.** Tournament history records what happened,
  who or what requested it, and which rules and pairing inputs were used.
- **Rules and draws are reproducible.** A generated pairing retains its input snapshot,
  ruleset version, strategy version, and random seed.

## Planned areas

Packages are introduced only when an epic gives them real behavior.

| Area | Responsibility |
|---|---|
| `domain` | Tournament entities, value objects, scoring and standings rules, and valid state transitions. No I/O. |
| `rules` | Versioned rules profiles, including WESPA profiles as their requirements are defined. |
| `pairing` | Pure pairing strategies and validation, exposed through a request/result contract. |
| `application` | Operations and queries that coordinate the domain, persistence, pairing, and reports. Owns transactions, previews, and confirmations. |
| `storage` | SQLite persistence, migrations, and reconstruction of domain state. |
| `reports` | Deterministic generation of pairing sheets, standings, and other artifacts. |
| `assistant` | LLM provider integration that turns natural language into queries or proposed operations. |
| `tui` | The first interactive front end. |

The `pairing` module is deliberately self-contained. It uses its own frozen request and
result types and has no dependencies on the domain model, storage, application layer, LLM,
or user interface. The application layer translates current tournament state into a
pairing request and validates the returned result before applying it.

## Dependency direction

```text
tui ---------> assistant
 |                 |
 |                 v
 +----------> application ---> domain
                   |
                   +--------> pairing
                   |
                   +--------> storage / reports
```

Dependencies point inward toward the tournament model. The domain and pairing modules
never import storage, application, assistant, or UI code. The assistant adapter reaches
tournament data only through application operations and queries. Storage and report
generation sit behind application-owned boundaries so the core does not depend on SQLite
or file-system details.

## Operations and proposals

State changes go through named application operations, not direct record editing.
Read-only queries are side-effect free.

An operation that changes tournament state exposes a preview and executes from a stored
proposal rather than from a reinterpretation of the original natural-language request. A
proposal is bound to the state version it was prepared against and is rejected if that
state has changed. Each operation declares whether confirmation is required.

The operation definitions are the shared contract for the TUI, automated tournament
runner, and future GUI or web clients. Tool definitions for the LLM are derived from the
same contract.

## Tournament lifecycle and persistence

Rounds have explicit states covering pairing, play, scoring, and completion. Corrections
are recorded rather than erased. A correction or roster change that would invalidate
later rounds is refused unless a specific operation handles the downstream effects.

Each database stores its schema version, tournament ruleset identity, and application
audit history. Pairing-related changes also retain the generated draw's inputs and
algorithm metadata. SQLite transactions protect each state change, and a future
multi-user service will be the single writer for a tournament file.

## Testing strategy

- Domain and pairing logic are tested directly with no database or model provider.
- Pairing strategies are checked with both deterministic scenario fixtures and general
  invariant tests. Unsupported or unpairable cases must return clear diagnostics rather
  than an approximate draw.
- Automated tournaments drive the same application operations as interactive clients,
  using scripted or seeded dummy results, and produce inspectable pairing and standings
  artifacts.
- Assistant behavior has its own evaluation corpus. Those tests check interpretation,
  clarification, and proposed operations; they do not replace engine tests.
