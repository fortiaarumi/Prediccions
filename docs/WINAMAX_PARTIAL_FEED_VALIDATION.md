# Winamax partial feed validation

## Scope and states

The football index is assessed in the requested competition scope. The 80% threshold remains an aggregate completeness indicator. It does not certify individual odds. `received_valid_ratio` is verified matches divided by received matches; `expected_coverage_ratio` is verified matches divided by an expected count when that count can be derived. The diagnostic records whether the expected count came from Winamax tournament metadata or an estimate based on active fixtures in the local cache. If neither source is available, the expected denominator is explicitly unknown.

- `COMPLETE`: at least 80% of received fixtures pass individual verification and, where known, at least 80% of the expected fixtures are represented. It is a threshold label, not a claim of 100% coverage; consult both ratios.
- `PARTIAL`: the payload is interpretable and has at least one individually verified fixture, but either coverage ratio is below 80%.
- `INVALID`: the payload structure is unusable or no fixture passes individual verification. No odds are exposed from this capture.
- `EMPTY`: the response has no fixtures.
- `STALE`: a quote's timestamp exceeds the configured freshness policy. This is emitted on the odds result; the underlying feed-integrity assessment remains available in diagnostics.

## Individual fixture and market checks

A fixture is eligible for lookup only when its key and explicit match ID agree, both competitor names exist, its main bet is uniquely associated with that fixture, and the main market has three distinct, available selections with recognizable home/draw/away roles. Each referenced price must parse as a finite decimal value strictly above 1. Explicit bet, outcome, and match associations must agree. Explicitly suspended, closed, settled, or unavailable records are rejected.

For detailed markets, the detail response must identify the same fixture and competition. Every selection referenced by a candidate market must have a valid price and association; recognized two-way, double-chance, and both-teams-to-score markets also require their full selection set. A market with an incomplete selection set is dropped. The existing market-name/category parser determines which market types and lines can be published. Unknown types remain unavailable. A verified full-time 1X2 remains the fixture identity gate: current local evidence does not establish that other markets can independently prove fixture identity.

## Persistence and freshness

Only a `COMPLETE` feed replaces the durable shared football snapshot. The new partial acceptance policy is currently disabled by default (`WINAMAX_PARTIAL_FEED_ACCEPTANCE=0`); production continues to use the previous whole-capture acceptance rule. The opt-in policy is not activated for publication. The previous cache may be consulted to estimate expected coverage or as a fallback after fetch failure, but a fallback retains its original timestamp and remains subject to freshness checks. An event or market absent from a partial response is not filled from the previous snapshot.

Fixture-level or detail-level capture timestamps are preserved when present. The provider payload does not supply a separate capture timestamp for every individual price, so prices from one response share that response's capture time; the system cannot prove intra-response quote age more precisely.

## Fetch and lookup diagnostics

`fetch_status` reports whether the current lookup used a fresh capture or a `CACHE_FALLBACK`; `fetch_error` and `fetch_http_status` retain the latest request/parser result. `diagnostics.latest_capture` records that current-attempt result, while `diagnostics.feed.capture.snapshot_source` states whether the feed assessment describes `current_capture`, a `cached_snapshot`, or `no_usable_snapshot`. A cached snapshot's original `captured_at` remains unchanged and is still rejected when it exceeds the freshness limit. An empty index, missing `matches` key, invalid `matches` container, blocked response, and network error are separate failure reasons; none proves that Winamax does not offer a particular fixture.

An explicitly empty index may be retried once. Missing keys, invalid containers, HTTP blocks, and rate limits are not retried. A source failure is reported as `SOURCE_UNAVAILABLE`; `NO_MATCH_ASSOCIATED` is reserved for a usable competition response where event association was actually attempted and failed. This distinction also feeds the combo diagnostics: `NO_MATCHES`, `SOURCE_UNAVAILABLE`, `NO_VERIFIED_QUOTES`, `INSUFFICIENT_DISTINCT_MATCHES`, and `NO_FEASIBLE_COMBINATION` represent different causes.

## Known limitations

- The expected fixture count may be unknown. A local-cache estimate can overstate current coverage when schedules change; it is diagnostic and does not by itself block verified fixtures.
- Scheduled match times are now passed by the production callers. Source epoch values are formatted by `datetime.fromtimestamp` into naive database strings; existing records do not encode whether the host was configured for UTC or Europe/Madrid. The matcher therefore tests UTC and valid Europe/Madrid wall-time interpretations (including both real DST-fold instants) and requires exact agreement at minute precision with the Winamax UTC kickoff. Explicit offsets/epochs have one UTC interpretation; nonexistent Madrid spring-gap times are discarded as local interpretations. There is no fuzzy time tolerance. A postponed fixture only matches if the database schedule has been updated; otherwise the mismatch fails closed. Duplicate fixtures at the same team pair and kickoff remain ambiguous.
- Team aliases are normalized through the project's known team-name mapping. Unrecognized provider naming differences fail closed, which can reduce coverage.
- Only supported, explicitly recognized market names/categories are extracted. The payload does not always expose complete market metadata; uncertain or incomplete markets are omitted.
- The synthetic 24/33 fixture tests the failure mode, but the original historical response is not available locally and has not been reconstructed.
- `force_fresh` is rejected unless the scraper is constructed in offline mode. Repository search finds its only explicit use in an offline historical test; production callers do not set it. Offline mode does not fetch Winamax data.
- `WINAMAX_PARTIAL_FEED_SHADOW` defaults to enabled. For a successfully parsed capture, the legacy and new validators inspect the same in-memory payload; no second Winamax request is made. A compact `[WINAMAX_PARTIAL_SHADOW]` JSON line reports acceptance, coverage, rejection counts, verified main markets, recovered fixture count, and potential combo/value input counts. It contains no prices, credentials, or raw provider payload. These counts describe possible inputs, not computed combo or value-bet recommendations. Shadow results do not alter exported quotes.
- Shadow results require an interpretable capture. Recent production attempts with an empty/invalid football index have no meaningful shadow comparison; they provide no evidence for enabling `WINAMAX_PARTIAL_FEED_ACCEPTANCE`. Keep partial acceptance disabled until successful captures can be reviewed against the individual fixture checks above.
