# Two-setup Tradovate DEMO lane (MES/MNQ)

**Status:** IMPLEMENTED. PR #1294 merged into `main` at `a84d433` on 2026-11-19 (code head `21bd34e`). **Not deployed.** Disabled by default.
**Code:** `context/two_setup_demo_lane.py` (policy, limits, state), `context/two_setup_demo_runtime.py` (broker envelope).
**Tests:** `tests/test_two_setup_demo_lane.py`.
**Evidence authority:** none. This lane is an execution route for demo evidence. It grants no promotion path and changes no verdict in `docs/strategy-rules/Strategy_Inventory.md`.

> **Inventory context.** Both setups were rejected as candidates by the #911 MNQ sustained-trend family audit (2026-09-22: EMA pullback PF 0.8587; Strat 22 continuation PF 1.1065 with H1 negative). The demo lane collects broker-real fills for these shadow setups. It is not evidence that either setup has an edge.

## What it trades

| | |
|---|---|
| Setups | `strat_22_continuation` (shadow name `strat_22_continuation_observed`), `ema_pullback_trend` |
| Markets | MES, MNQ |
| Signal source | The runner's existing 15M `shadow_candidates` |
| Size | 1 contract per order, always |
| Broker | Tradovate **demo** only; a live broker or `LIVE_TRADING_ENABLED` ≠ false is refused |

Entry, stop and target come from the shadow candidate. The stop is rounded away from entry to the tick, and entry and target are rounded to the nearest tick. `ema_pullback_trend` keeps its 2.2R target.

**Order:** one resting OSO per signal. The parent is a StopLimit at entry when price must travel to it, otherwise a Limit at entry. The parent is `Day`; the children are a GTC Limit target and a GTC Stop. There is no market entry and no re-price.

## Time rules (ET, America/New_York zone rules, DST-correct)

| Window | Rule |
|---|---|
| **Flat window: bars starting 09:30:00–11:04:59** | Lane holds **no position and no resting order** on MES or MNQ. Candidates are skipped as `four_hr_flat_window`. Anything still held when such a bar starts is cancelled or closed (`FLAT_WINDOW_UNFILLED` / `FLAT_WINDOW_CLOSE`). |
| **Entry window: bars starting 11:05–15:44** | New entries allowed, with a full per-market cap. Because the lane admits on 15M bars, the first realistic entry is the **11:15** bar. |
| **15:45** | Resting entries are cancelled and open positions closed (`EOD_UNFILLED` / `EOD_CLOSE`). The 16:02 timer (`scripts/wide_stop_demo_eod_fallback.py`) runs the lane EOD before the 4HR fallback. |
| Weekends | No entries. |

**Clock basis:** window membership uses the bar **start** time, the same basis as 4HR's detection window (`context/wide_stop_forward_collector.py` `_in_detection_window`, bar start in [09:30, 11:00), last 4HR entry bar = 10:55 5m). Bar close is used only for signal staleness (>10 min = `stale_signal`) and the 15:45 EOD.

## Limits

| Limit | Value | Skip reason |
|---|---|---|
| Per-market cap | `TWO_SETUP_DEMO_MAX_OPEN_PER_MARKET` (1–3). Resting entries, pending submissions, open lane positions **and open/pending 4HR** all count | `market_cap_full` |
| Stop risk | ≤ `TWO_SETUP_DEMO_MAX_STOP_RISK_USD` (≤ $200) per contract | `stop_risk_exceeds_cap` |
| Daily budget | `gross realized losses today + open lane risk at stop + new risk ≤ TWO_SETUP_DEMO_DAILY_LOSS_LIMIT_USD` (≤ $1,000). Gross = sum of losing trades net of commission; wins never offset it | `daily_loss_budget` |
| Netting | No opposite direction on a market where the lane or 4HR holds a position | `opposite_direction_open_same_market` |
| Account attribution | Every position and working order must belong to 4HR or the lane, by id and net qty | `account_not_explained` |
| Unresolved lane order | Any `pending_submit` / `reconcile_required` row blocks new entries | `lane_submission_unresolved` |
| Day roll with live orders | Blocks new entries until managed | `prior_day_orders_unresolved` |

4HR keeps its own cap of 1, its ledger and its $400 lane daily loss. 4HR risk never consumes the lane budget.

## Coexistence with 4HR (shared, netting demo account)

* **Time separation, not a gate.** 4HR's entry path (`_account_entry_gate`, naked-position `flatten_position`) is the unchanged base code. The flat window keeps the lane off the account whenever 4HR can enter. If the lane ever has something left, the base gate refuses 4HR (`broker_account_not_flat`), which is the fail-closed outcome.
* **Exit resolution** is the only 4HR-core hook (`_two_setup_aware_resolve`). If the lane traded MNQ on its state day, 4HR resolves from its own stop/target child ids. Any error returns "unresolved", never a contract-flat guess.
* **Locks:** lane lock → 4HR collector lock only (timed 15 s). 4HR never takes the lane lock.
* **4HR state** (`tradovate_demo_evidence/hypothetical_ledger/tradovate_demo/demo_state.json`) is read-only to the lane.

## Closing a lane trade

Every lane market close (EOD, flat window, lost protection) runs under the 4HR collector lock, in this order:

1. Pre-checks: broker ready, login, account pin, exact front-month contract.
2. 4HR state is readable and no 4HR submission is pending; the account is readable.
3. **Lot check:** account net − 4HR's own lot must be in the lane's direction and within [lane open lots, open + resting] on that market.
4. Cancel the trade's own stop and target, then send one 1-lot market close.

| Situation | Result |
|---|---|
| Lock busy, or any state/account read fails | `CLOSE_DEFERRED`; bracket untouched; retried next bar |
| Lot gone, wrong side or wrong count | `reconcile_required` + manual-check alert; **nothing sent** |
| Close refused after children cancelled | 1-lot GTC stop restored at the original level (`CLOSE_REFUSED_STOP_RESTORED`); restore failure → `reconcile_required` |
| Close outcome unknown | `reconcile_required`; no new stop |

`liquidateposition` is never used by this lane.

## Settings

The lane is off unless both flags are `true`. When armed, every value must be present and valid or the lane places no orders (`lane_config_error`). See `.env.example`.

| Env var | Value |
|---|---|
| `TWO_SETUP_DEMO_ENABLED` | `true` / `false` (absent = off) |
| `EXPECTED_PROOF_TWO_SETUP_DEMO_ENABLED` | `true` (proof pin) |
| `TWO_SETUP_DEMO_MAX_OPEN_PER_MARKET` | 1–3 (spec 3) |
| `TWO_SETUP_DEMO_MAX_STOP_RISK_USD` | 0 < x ≤ 200 (spec 200) |
| `TWO_SETUP_DEMO_DAILY_LOSS_LIMIT_USD` | 0 < x ≤ 1000 (spec 1000) |
| `TWO_SETUP_DEMO_EPOCH_START` | offset-aware ISO time |
| Also required | `BROKER=tradovate`, `TRADOVATE_ENV=demo`, `LIVE_TRADING_ENABLED` absent/false, numeric `TRADOVATE_EXPECTED_ACCOUNT_ID`, `MAX_CONTRACTS_HARD_CAP=1` |

**Halts:** `RiskEngine` has no single global halt switch, and the lane does not call `RiskEngine`. The lane honors `demo_execution_hold_sessions` (via `order_placement_allowed`), the live-trading refusal, and its own gross-loss budget.

## Evidence

Everything is written under `<log_dir>/two_setup_demo/`:
* `events_<ET date>.jsonl`: SKIP, ORDER_SUBMITTED, ORDER_NOT_PLACED, FILL, NO_FILL, OUTCOME, CLOSE_DEFERRED, CLOSE_REFUSED_STOP_RESTORED, RECONCILE_REQUIRED;
* `daily_metrics_<ET date>.json`;
* `state.json`;
* `order_submissions/`.

Every row is tagged `evidence_lane=two_setup_demo_v1`, `evidence_class=tradovate_demo_two_setup`, `pooled_with=[]`, `promotion_path=false`, `broker_environment=demo`, `live_trading_authorized=false`. Nothing is written to the 4HR demo, shadow, paper, Track B or real-book journals. `margin_used` is `"not available"`.

## Operator checks

* **Disarm:** set `TWO_SETUP_DEMO_ENABLED=false`. A disabled lane with live orders still manages and closes them.
* **Stuck trade:** a `RECONCILE_REQUIRED` event plus a Discord "manual check" alert. Check the Tradovate demo account by hand, then resolve the lane row. While it is unresolved the lane takes no new entries, and the base 4HR gate refuses 4HR entries if the lot is still on the account.
* **Read evidence on the box:** `afs-ro ls|cat|tail|grep` under `two_setup_demo/` (the box `log_dir` is assumed to be `/root/afs-shared/logs`; UNVERIFIED).

## Not verified

Real Tradovate acceptance of the OSO body, the 1-lot close, the restore stop and `Completed` handling; three same-direction brackets on one netted contract in demo. Everything is tested against fakes or the real `TradovateBroker` with HTTP stubbed.

## Before any deploy

A prereg with fixed thresholds, evidence, a staged rollback, and an explicit operator GO. A round-3 independent re-review of `21bd34e` (after AFS-0784) is not recorded on the PR (UNVERIFIED). Being merged does not arm the lane; it stays off until the operator sets both flags on the box.
