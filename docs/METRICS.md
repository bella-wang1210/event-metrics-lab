# Metric contract

All timestamps require a timezone and are normalized to UTC with microsecond precision. No local timezone or daylight-saving interpretation enters the report.

- **Event visibility:** `occurred_at < cutoff` and `received_at <= known_at`. Event-time bounds are exclusive; knowledge bounds are inclusive.
- **Canonical signup:** earliest visible signup for each user by `(occurred_at, event_id)`. Its UTC date is the cohort; its channel determines attribution. Later signups do not add users. Late earlier signups can move both cohort and channel.
- **Signup count:** distinct canonical registered users in each `(cohort_date, channel)` group. Unknown-signup events are retained but do not contribute until their signup is visible.
- **Activation window:** `[signup, signup + 24 hours)`. A user activates when the earliest qualifying goal creation lies within this window. Pre-signup goals do not qualify. Additional goals never add another activated user.
- **Activation eligibility:** `cutoff >= signup + 24 hours`. The activation numerator and denominator include only these mature users. This avoids treating unobserved time as failure.
- **Activation rate:** mature activated users / activation-eligible users.
- **D7 window:** the entire UTC calendar date `signup date + 7 days`. This is calendar-day retention, not a rolling 168–192 hour window. Any return in that date qualifies, whether or not the user activated.
- **D7 eligibility:** cutoff is at or after UTC midnight at `signup date + 8 days`.
- **D7 retention:** eligible users with a D7 return / all D7-eligible registered users. Activated users are not the denominator.
- **Empty denominators:** rates are JSON `null`, not zero. Empty cohorts produce no row. Counts remain integers; API rates are unrounded ratios. README percentages are formatted from generated ratios.
- **received_at:** trusted server receipt time of the first accepted delivery; retries preserve it. Replay fixtures inject a server clock, never submit this field in the public event payload.
- **Duplicates and conflicts:** same ID and canonical payload is a retry. Different payload under the same ID is rejected atomically with 409. Multiple IDs for a user's same behavior still contribute at most one user to a numerator. Convergence excludes contradictory ID payloads because rejection intentionally preserves the first accepted event.
- **Corrections:** no event-time watermark discards late data. With a fixed cutoff, increasing known_at can change historical counts, rates, cohort, and attribution. Old knowledge snapshots remain reproducible from the immutable ledger. Maturity is not completeness.

The JSONL fixtures specify the experiment, including all timestamps. The offline reference consumes those raw deliveries, deduplicates them independently, and fully rebuilds the metric groups without production SQL.
