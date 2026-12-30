# Architecture

This document records the boundaries of Dornkirk and the parts implemented so far. The
repository is built in vertical epics; packages for future areas appear when they have real
behavior.

## Principles

- **The engine is authoritative.** The LLM will interpret requests and explain results.
  It does not calculate scores, standings, ratings, or pairings, and it does not write
  tournament data directly.
- **The engine does not require an LLM.** Domain, application, storage, and future
  simulation tests run without a model provider.
- **A tournament is a local record.** Each tournament is stored in one SQLite database
  file that can be copied, archived, and inspected independently.
- **Changes are explicit and attributable.** Every successful mutation records who or
  what requested it, which operation ran, and what changed.
- **Rules and draws are reproducible.** Future pairing draws will retain their input
  snapshot, ruleset version, strategy version, and random seed.

## Package layout

| Area | Status | Responsibility |
|---|---|---|
| `domain` | Implemented | Tournament, division, player, and ruleset-reference models; typed identifiers, domain errors, roster rules, and lifecycle transitions. No I/O. |
| `application` | Implemented | Per-tournament operations and queries, attribution and audit records, clock/ID protocols, and the repository contract with an in-memory implementation. |
| `storage` | Implemented | One-file SQLite repository, transactional schema migrations, audit persistence, and optimistic version checks. |
| `pairing` | Planned | Pure pairing strategies and validation through a frozen request/result contract. |
| `rules` | Implemented | Pure, versioned WESPA scoring profiles and derived division standings. No I/O. |
| `reports` | Planned | Deterministic pairing sheets, standings, and printable or machine-readable artifacts. |
| `assistant` | Planned | LLM provider integration that turns natural language into application queries or proposed operations. |
| `tui` | Planned | The first interactive Textual front end. |

The future `pairing` module will be self-contained. It will use its own frozen request and
result types and have no dependencies on the domain model, storage, application layer, LLM,
or user interface. The application layer will translate current tournament state into a
pairing request and validate the returned result before applying it.

## Dependency direction

```text
tui ---------> assistant
 |                 |
 |                 v
 +----------> application ---> domain
                   ^
                   |
                storage
```

The domain imports no other Dornkirk package. The rules layer imports only the domain to
derive standings from immutable tournament snapshots. The application layer imports the
domain and defines the repository protocol it needs. The storage adapter imports
application and domain types to implement that protocol; domain and application code
never import storage. Future front ends and adapters reach tournament state through
application operations and queries rather than through SQLite.

## Operations, audit, and versions

State changes go through named methods on `TournamentService`. Read-only queries return
the current immutable domain snapshot and the ordered, immutable audit history.

Every mutation receives a `RequestContext` identifying an actor and whether the source is
a human, automated runner, or assistant. A successful mutation:

1. applies one pure domain transition, producing the next immutable tournament snapshot;
2. creates one `AuditEntry` for that resulting state version, with a UTC timestamp and
   structured details;
3. asks the repository to save the new state against the version it was loaded from.

The repository commits the tournament state and matching audit entry atomically, or
commits neither. Failed domain operations produce no audit entry and no version change.
Saving against an outdated version raises a stale-state error and writes nothing.

The proof of concept uses one repository and service per opened tournament. The service
generates opaque IDs for new tournaments, divisions, and players; display numbers remain
separate, division-local labels. When a caller omits a display number on add or move, the
service chooses the lowest free positive number in the target division.

E6 will add previewing, stored proposals, confirmation policy, and schemas generated for
LLM tools and other clients on top of these operations.

## Tournament lifecycle and persistence

The current lifecycle is:

```text
setup ──► in_progress ──► completed
```

Configuration and roster changes are allowed only during `setup`. Starting requires a
non-empty ruleset reference, a positive planned round count, and at least one player in
every division. The resulting domain snapshots are immutable; successful transitions
increment the state version and failed transitions leave the original snapshot untouched.
Event-day changes, rounds, results, and corrections arrive with later epics.

Each SQLite file holds one tournament, its divisions and players, its audit entries, and
its migration history. Database transactions protect every write. The adapter uses
foreign keys, uniqueness constraints for per-division display numbers and WESPA IDs, and
version checks. WAL mode is intentionally not enabled: with the single-writer model and
rollback journal, a cleanly closed tournament is one portable file.

Schema migrations run transactionally when a file is created or opened. A failed migration
rolls back its schema changes and history entry. Opening a file made by a newer schema is
refused. Updates synchronize child rows instead of deleting and reinserting the whole
roster, so future tables that reference divisions or players are not needlessly cascaded.

A future multi-user service will be the single writer for a tournament file.

## Testing strategy

- Domain tests run directly against immutable snapshots with no database, clock, or model
  provider.
- Application tests use the in-memory repository and fake clock/ID generation to verify
  operations, versioning, audit records, failures, and stale writes.
- Storage tests use real temporary SQLite files and cover migration rollback, schema
  refusal, persistence round trips, file copying, constraint enforcement, transaction
  rollback, and stale saves.
- The E1 acceptance test drives the public API against a real SQLite file, exercises the
  complete setup workflow including refused changes, copies the closed database, reopens
  it, and compares tournament state and audit history. It also runs the headless usage
  example.
- Future pairing strategies will be tested with deterministic scenarios and invariant
  checks. Automated tournaments will drive the same application operations as interactive
  clients. Assistant behavior will have a separate evaluation corpus for interpretation,
  clarification, and proposed operations.
