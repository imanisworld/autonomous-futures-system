# STRATEGY INVENTORY
**Autonomous Futures System — Master Reference**
*Evidence classifications reconciled through 2026-11-11; edge-decomposition audit verdicts applied 2026-09-07 with the 4HR trigger-timing correction and #798/#799/#807 observation lanes below. 12HR Miyagi evidence verdict set to WAIT on 2026-09-24 by Operator ruling AFS-0063. The prior repo label was PROMISING BUT UNPROVEN. See the Miyagi profile. 2026-11-09: the 4HR Re-Trigger MNQ treatment/continuation subset is OVERFIT and the broad 4HR MNQ evidence verdict is WAIT, with no execution-posture change. 60M 3-2-2 First Live is **OVERFIT** as of 2026-11-11 (was PROMISING BUT UNPROVEN, AFS-0523): trial `T-2026-11-11-prereg-322-afs0523-slice-success-2026-11-11-01` ran both declared slices once (AFS-0665 GO, AFS-0676/AFS-0677 results; evidence PR #1289, merge `199e3243`), and Imani ruled the inventory status change in AFS-0678. NQ 2010-2019 FAIL; MNQ 2019-2024 WAIT_CI; combined FAIL / OVERFIT. 3-2-2 is closed in its current form. See the 3-2-2 profile. No futures strategy is currently validated (broad 4HR MNQ WAIT, 12HR Miyagi WAIT, 3-2-2 OVERFIT). Sources: operator ledger AFS-0523, and the 2026-11-09 falsification (report kept private, not committed).*

> **Authority (governance, 2026-09-25):** this file is the **single current authority** for strategy evidence verdicts and execution-posture labels. Dated `docs/futures-current-status-*.md` files, handoffs, and reconciliation notes are provenance/narrative only and must not independently declare a competing current strategy status. Experiment/attempt history lives in `docs/research-trial-ledger.jsonl`. Runtime enablement remains box/config truth — never inferred from this inventory alone. Agent role lock: `AGENTS.md` (§ Research agent roles / Strategy / evidence source of truth).

---

## How to read this document

Every strategy is classified across eight evidence dimensions, plus a diagnostic column and a separate execution-posture column. Evidence quality and execution/runtime authority are intentionally different fields:

| Dimension | What it means |
|---|---|
| **Rules complete** | Written rules are objective and reproducible — two independent implementations produce the same signal |
| **Detector built** | Python function exists that reads bars and outputs signal/entry/stop/target |
| **Replay parity** | Live and replay formulas are proven identical |
| **Honest fills** | Results use IOC-faithful or realistic fill model, not always-fills |
| **Walk-forward** | Both chronological halves independently positive |
| **Slippage tested** | Edge survives at 2-tick and 3-tick adverse slippage |
| **Sample adequate** | Enough trades to draw directional conclusions (minimum 30 per cell) |
| **Primary failure stage** | Where the edge disappears in the standardized waterfall (`SIGNAL_NOT_DIRECTIONAL` → `BRACKET_DESTROYS_EDGE` → `RISK_GATES_REMOVE_EDGE` → `FILL_MODEL_REMOVES_EDGE` → `SURVIVES_*`); diagnostic, not a verdict — see `docs/edge-decomposition-audit-2026-09-07.md` |
| **Execution posture** | Descriptive collection/execution state (research, observation, paper evidence, guarded DEMO evidence, parked, retired). This is **not** an evidence verdict and never grants runtime authority; the box/config remains authoritative. |
| **Evidence verdict** | Evidence classification only. **Must stay the last column** — `ops/project_check/daily.py` reads the final cell of each Master Table row as the verdict |

Evidence-verdict taxonomy:
- **VALIDATED** — passes the required evidence dimensions and validation gates
- **PROMISING BUT UNPROVEN** — positive evidence exists, but validation is incomplete
- **WAIT** — insufficient evidence or an unresolved prerequisite blocks a stronger evidence classification
- **OVERFIT** — a preregistered out-of-sample test failed or did not hold; the in-sample result is not evidence of an edge
- **RESEARCH ONLY** — concept/specification evidence only; not validated as a strategy
- **BROKEN** — tested formulation fails its required evidence/fidelity criteria
- **RETIRE** — negative/superseded evidence with no approved recovery path
- **NOT CLASSIFIED** — no AFS ruling has assigned an evidence verdict; the row records facts only

Execution posture is recorded separately and may include **research only**, **observation only**, **paper evidence only**, **guarded DEMO evidence**, **parked**, or **retired**. Legacy `PAPER PROOF` wording is an execution/evidence-collection posture, not an evidence verdict. None of these labels proves what the VPS is currently running.

---

> **Runtime boundary (reconciled 2026-09-22):** the final **Evidence verdict** column is evidence-only. The separate **Execution posture** column describes intended/known collection authority but does not prove current VPS service state, environment pins, enabled concepts, feeds, or broker routing. Those remain box-side facts to verify separately.

> **Observation-lane update (2026-09-20):** #798 adds read-only 4HR 4H 2→2 continuation treatment tagging to natural 1m 4HR observer events. #799 adds read-only Signa futures context tagging to futures journal context. #807 upgrades that futures context to v2 by referencing shared Signa snapshots (`snapshot_ids`, `snapshot_refs`, `snapshot_status`) when available. These are segmentation metadata only: no strategy replacement, paper-fill authority, DEMO authority, live authority, Signa entry gate, risk change, stop/target change, or broker route was added.

> **Edge decomposition audit (2026-09-07, PR #483, `docs/edge-decomposition-audit-2026-09-07.md`):** every lane below marked with a *Primary failure stage* was pushed through one standardized waterfall — raw signal → next-bar time-exit control → documented bracket (plan-price vs resting fill) → structural `RiskEngine` gates → isolated `ReplayEngine` (floors off / frozen) → production IOC at 1/2/3 ticks — after reproducing the #334/#340/#366/#372 binding baselines to the cent. The lanes split into three families by *entry style*:
> 1. **Close-confirmed level predicates** (ORB Reclaim MNQ/MES, ORB Breakout, VWAP Hold): `SIGNAL_NOT_DIRECTIONAL`. Next-bar-open control ≈ $0 or negative; every historical positive was a plan-price fill artifact (plan − resting-order delta +$20.7k / +$9.8k / +$23.0k / +$102.9k). Gates admit 79–96% and the admitted set is still negative. Nothing here is being removed by the risk architecture.
> 2. **Armed-trigger day strategies** (4HR MNQ, 3-2-2, Miyagi MNQ): the 2026-09-07 standardized waterfall classified them as `RISK_GATES_REMOVE_EDGE`, and the real-account stop/R:R constraints still bind. **4HR and 3-2-2 both received trigger-timing corrections on 2026-09-18.** 4HR: same 81 candidates, old trigger backfill +$2,886.60 / 80 fills, completed-5m IOC8 +$1,266.24 / 37 fills, causal pre-armed touch +$1,414.60 at 1 tick and +$1,294.60 at 3 ticks with both halves positive. **3-2-2 historical headline corrected:** the 2026-09-18 causal pre-armed aggregate (+$2,709.66 / 33 resolved wins at 3 ticks) was produced by a day-only resolver later proven to walk same-date evening bars when the exact EOD bar was missing; #1057 fixed that resolver. Corrected 2026-10-04 (T-2026-10-04-prereg-322-corrected-eod-rerun-2026-10-04-01): pre-armed First Live 34 candidates / 33 fills / 32 resolved / 32-0, +$2,471.64 at 3 adverse ticks, H1 +$1,128.32 / H2 +$1,343.32; one row (2025-01-20) moved to EOD_BAR_MISSING under #1057. Prospective 1m-observer evidence remains 0 arms / 0 touches. The current real-account stop/R:R incompatibility, the $6,000 real-equity threshold, and the no-promotion posture remain unchanged. **3-2-2 later became OVERFIT on 2026-11-11 (slice-success trial, AFS-0677/AFS-0678); see its profile.** Miyagi's evidence verdict is **WAIT** (Operator ruling AFS-0063). It remains a research detector, not executable or promotable under current account and runtime constraints, and nothing is activated. See the Miyagi profile.
> 3. **Transition failed-breakdown reclaim**: `BRACKET_DESTROYS_EDGE`. Weak positive drift (t ≤ 1.9) converted to PF 0.80 by the fixed bracket; structurally inadmissible as documented.
>
> A same-day correction (PR #484) applies: the 4HR "one-gate ablation" doc's arms were apply-only-that-gate arms; a true ablation admits 12 candidates (+$1,846 bracket) without the stop cap and 4 without the trending gate.
>
> **Policy decision for family 2 (2026-09-07, Option B+ — `docs/wide-stop-day-strategy-policy-options-2026-09-07.md`):** the global cap and R:R floor stay unchanged. 4HR MNQ, 3-2-2 and Miyagi MNQ are **parked as incompatible with the current account size** — their median stops are 8.5% / 16% / 17% of the $1,500 account per contract — and recorded as not tradeable below **$4,000 (4HR) / $6,000 (3-2-2, Miyagi)** real equity. They stay in shadow to accumulate sample. The 2026-09-07 memo queued a hypothetical ledger using a 400-tick / $200 4HR cell and a 600-tick 3-2-2/Miyagi cell. On 2026-09-08 the 4HR paper cell was amended to 300 ticks / $150 (`docs/wide-stop-hypothetical-ledger-lane-amendment-2026-09-08.md`). That amendment is historical. On 2026-10-09 the active `wide_stop_4k` paper cell was restored to **400 ticks** and a **$400** lane daily-loss (`context/wide_stop_ledger_paper.py:4`, `:86-88`). The Tradovate demo order cap stays **300 ticks** (`context/wide_stop_execution.py:33-40`) and does not widen with the paper cell. Do not read the $4,000 reopening threshold as the paper-lane stop. Re-open criteria are pre-registered in the memo. Whether that paper cell is the one the box is collecting is UNVERIFIED from this checkout.

## Master Table

| Strategy | Rules | Detector | Replay parity | Honest fills | Walk-forward | Slippage | Sample | Primary failure stage (2026-09-07) | Execution posture (not evidence) | Evidence verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| ORB Reclaim — current/first_cross (MNQ+MES) | ✅ | ✅ | ✅ isolated own-account audit (#368) | ✅ ioc_limit | ❌ own drawdown breaker halts H2 | n/a — halted | ⚠️ n=38; MNQ −$164.44 / MES −$49.30 | `SIGNAL_NOT_DIRECTIONAL` — plan-fill artifact +$20.7k MNQ / +$9.8k MES; resting-fill bracket PF 0.78 / 0.89 on n=459 / 432 | No execution authority from this evidence classification; verify box/config separately | **BROKEN — negative evidence** |
| ORB Reclaim V4-R candidate | ✅ preregistered | ✅ research detector | ✅ isolated own-account audit (#368) | ✅ ioc_limit | ❌ H2 −$451.20 vs H1 +$900.57 | not established | ⚠️ n=31 | not separately decomposed (same close-confirmed family as the row above) | Research only; no execution authority | **WAIT** — positive aggregate, fails frozen H2 + concentration gates |
| 4HR Re-Trigger (MNQ) | ✅ — retrigger is a level touch, no 5m close required | ✅ detector; 1m bars deployed 2026-09-18 but natural-1m 4HR evidence did not collect because the reader required `enabled_concepts`; observation-only state is separate and its epoch starts only after deploy plus runtime verification (`docs/4hr-natural-1m-observation-epoch-2026-10-01.md`); #798 treatment tag remains metadata only | ⚠️ full-engine/risk parity audited; trigger-time parity corrected offline 2026-09-18, prospective natural 1m proof pending | ✅ pre-armed stop-touch: broad control 80/81 fills, +$1,414.60 at 1 tick; 4H 2→2 treatment subset 29 fills, +$1,444.58 / PF 2.032 at 1 tick; old +$2,886.60 trigger-backfill headline retired | ✅ broad pre-armed 3-tick H1 +$802.80 / H2 +$491.80; treatment 3-tick H1 +$663.28 / H2 +$739.30 | ✅ broad +$1,294.60 at 3 ticks; treatment +$1,402.58 at 3 ticks | n=81 / 80 broad pre-armed fills; treatment n=29 but top-three-month concentration about 94–96%; forward causal-1m sample still pending | historical `RISK_GATES_REMOVE_EDGE` still applies to the real-account cap/R:R; **2026-09-18 timing defect proven; #798 treatment is observation metadata only** | Hypothetical paper + guarded DEMO evidence; treatment observation only; parked for real-account execution under current risk constraints | **WAIT** |
| 4HR Re-Trigger (MES) | ✅ | ✅ | ✅ full-engine audit (#372) | ❌ 50/76 IOC fills but net −$346.50, PF 0.75 | ❌ bracket H2 −$634.99 | ❌ 3-tick PF 0.65 | n=76 / 7 production attempts / 4 fills | `RISK_GATES_REMOVE_EDGE` on the mechanical rule, but the signal is weak (bracket PF 1.07, IOC negative) — no edge to recover | Parked / no execution authority | **BROKEN** |
| 12HR Miyagi | ✅ | ⚠️ research detector only (`research/detector_12hr_miyagi.py`); `strat_12hr_miyagi` is not wired into `signal_engine.py` | ✅ completed-hour lookahead repaired (#776) and trigger-touch bar stop/T1 suppression fixed repo-side 2026-09-19; no full-engine result possible | ⚠️ causal trigger-bar A/B at 2 ticks: MNQ 8 fills, 6W/2L, **+$425.33 / PF 2.322**; MES unchanged +$138.85 / PF 1.593 | ⚠️ MNQ H1 +$291.82 / H2 +$133.51, but H2 has only 1 fill; MES H2 −$1.84 at 2 ticks | ✅ causal MNQ remains positive through 4 ticks (+$409.33 / PF 2.257); MES H2 negative at 2–4 ticks | ❌ MNQ n=8, MES n=10 — far below any cell minimum | MNQ remains `RISK_GATES_REMOVE_EDGE` under current account caps; MES remains weak; **replay identity is fixed and regenerated, but sample/risk blockers remain** | Research/shadow only; parked under current account-risk constraints; not wired into `signal_engine.py` | **WAIT** |
| 60M 3-2-2 First Live | ✅ — first live break, no close required | ✅ | ⚠️ full-engine/risk closure #367; trigger-time parity correction exists; #1057 fixed the historical day-only resolver that could cross a missing exact EOD bar into same-date evening bars | ⚠️ Corrected 2026-10-04 (T-2026-10-04-prereg-322-corrected-eod-rerun-2026-10-04-01): pre-armed First Live 34 candidates / 33 fills / 32 resolved / 32-0, **+$2,471.64 at 3 adverse ticks**; one row (2025-01-20) moved to EOD_BAR_MISSING under #1057; the 2026-09-18 +$2,709.66 / 33-0 headline is dated provenance only | ⚠️ corrected H1 +$1,128.32 / H2 +$1,343.32, both positive | ✅ positive at 1/2/3 adverse ticks (+$2,503.64 / +$2,487.64 / +$2,471.64) | n=34 historical population — consumed; 32-0 resolved with 0 stop hits is a small-sample flag, not proof; prospective 1m observer 0 arms / 0 touches | `RISK_GATES_REMOVE_EDGE` still applies to the real account — historical population was over the account cap / below the R:R floor; the corrected aggregate does not loosen those controls | Hypothetical paper + guarded DEMO evidence; parked (HOLD / PARKED) for real-account execution under current risk constraints below $6,000 real equity; no promotion authority. 2026-11-11 slice-success trial ran once per slice: NQ 2010-2019 FAIL (net −$194.18), MNQ 2019-2024 WAIT_CI (net +$223.38, worst loss −$205.98, UNSAFE at current sizing); closed in its current form (AFS-0676, AFS-0677, AFS-0678; #1289). Shadow collection continues until the next authorized release and feeds no decision; box state UNVERIFIED | **OVERFIT** |
| Six-micro daily TSMOM | ✅ preregistered (`docs/prereg-six-micro-daily-tsmom-forward-2026-10-10.md`, trial `T-2026-10-10-prereg-six-micro-daily-tsmom-forward-2026-10-10-01`) | ✅ paper collector `research/six_micro_daily_tsmom_paper.py`; no broker route | n/a — not the futures replay engine | not scored | not scored | not scored | 0 of 40 round-turns (`ops/forward_lanes_daily_proof.py:254`; `docs/afs-repo-readonly-closeout-2026-10-19.md`). No P&L is claimed | not decomposed — withdrawn before the single look | Retired 2026-10-18 as ABORTED/NOT_RUN. Not a strategy failure. Proof treats a disabled timer as the safe state (`ops/forward_lanes_daily_proof.py:29`, `:253-266`). This main's ledger still ends at RUNNING for the trial (jsonl lines 22-23). Commit `0a8ddfea` appended ABORTED and is not in this main history. Retirement recorded by AFS-0313, AFS-0317, AFS-0321, AFS-0322; the WAIT label itself is not classified by any AFS ruling. Box timer state UNVERIFIED | **NOT CLASSIFIED** (no AFS ruling assigns a verdict; see profile) |
| Trend R3 forward variants (CONTROL_R3_v2, V-A, V-B, V-C) | ✅ frozen under `research/trend_r3_forward/`; #1253 merged `4f9869f` (2026-11-06) | ✅ `research/trend_r3_forward/trend_variants_shadow.py`; writes nothing while inactive | n/a — shadow logger, not the futures replay engine | not run | not run | not run | no forward rows. `VARIANTS_START` is None (`trend_variants_shadow.py:48`); the driver prints NOT_ACTIVATED (`:751-752`) | not decomposed | Shadow source only. NOT_ACTIVATED. Two-sided alpha 0.0167 is the written later test (`:21-22`), not a result. Design/holdout P&L is not in this repo (UNVERIFIED). The RESEARCH ONLY label is not classified by any AFS ruling; shadow-only build authorized under AFS-0480/AFS-0485, reviewed AFS-0487, merge verified AFS-0492 | **NOT CLASSIFIED** (no AFS ruling assigns a verdict; see profile) |
| ORB Breakout — inverted (MNQ evidence lane) | ✅ | ✅ | ✅ | ❌ under the decision-time reference through the production PaperBroker (8-tick IOC, 1 adverse tick, pessimistic, #508 guard): **41 of 63 arms are `ENTRY_BRACKET_INVALID_AT_FILL`**; the 2026-09-07 "57 fills" used a fill one 5m bar late and held 37 fills beyond their own stop | ❌ admissible 22 fills: H1 +$75.18 / **H2 −$45.74** (2026-09-08) | n/a — nothing to stress | ❌ 22 admissible fills, +$29.44, PF 1.14 (`docs/inverse-orb-decision-time-replay-2026-09-08.md`); the +$1,026.64 / PF 5.28 (63 arms) and +$745.72 / PF 2.39 (n=111, 66/111 invalid) baselines are **RETIRED** | `BRACKET_DESTROYS_EDGE` — the mirrored 50-tick stop sits inside the breakout bar's own range (median favourable detachment 68 ticks at the decision close); the gated "positive" was the detached-fill artifact | **RETIRED / NOT ACTIVE** (#517, 2026-09-08); inverse env pins are accounting isolation only, not activation; no promotion authority | **BROKEN — negative evidence** (downgraded 2026-09-08) |
| MES 1-2-2 (`strat_122`) | ✅ | ✅ | ⚠️ 2026-09-19 pre-arm audit: final 15m arm-bar type/high/low are known only at bar close, exactly when the watched bar opens; **exact pre-open execution parity is not feasible as the same strategy identity**. Late non-Paper submission correctly fails closed. | ❌ 2026-09-23: booked entry is the trigger price inside the watched bar, but the decision (gate labels) is only final at that bar's close; entry at decision-close +1 tick turns the #547 year +$26 → **−$465** | ❌ older independent year (2024-09-23 → 2025-07-23): 28 trades, −$89, PF 0.84 even with booked fills; full 625 days −$32 | ✅ historical stress, but stronger slippage weakens/turns edge negative | 74 trades / 625 days; forward 0 | 15-pt target floor loses in every window; all in-sample profit is the 12 floor-unaffected trades (`docs/daily22-mes122-retirement-audit-2026-09-23.md`) | Paper evidence only; no broker route; retired as a promotion candidate 2026-09-23 | **BROKEN — execution/fill realism** (downgraded from PROMISING BUT UNPROVEN 2026-09-23) |
| VWAP Hold (MNQ NY) | ✅ fully specified in `strategy/signal_engine.py` (`_try_vwap_hold`) | ✅ | ✅ replay-engine population reused (2026-09-07) | ❌ under the decision-bar IOC reference the replay/production use: NY-only 35/107 fills, −$326.92, PF 0.49 (2026-09-07). The 2026-07-26 ✅ was the arrival-bar close, 5 min after the order | ❌ both halves negative under the decision-bar reference (2026-09-07) | ❌ (moot — negative at 1 tick) | n=107 armed / 35 filled NY-only; 348 / 105 blended — the 55-fill figure counted 20 fills that exist only under the 5-minute look-ahead | `SIGNAL_NOT_DIRECTIONAL` on the raw predicate (n=4,579); detached-entry gate selects a weakly positive subset (t ≤ 1.9, not NY-specific); the NY cell's sign is a fill-reference artifact (`docs/vwap-hold-reconciliation-2026-09-07.md`) | No execution authority | **BROKEN — negative evidence** (downgraded from PROMISING BUT UNPROVEN 2026-09-07) |
| VWAP Reclaim (MNQ NY) | ✅ cleanest of the 3 VWAP predicates | Partial | ✅ isolated, confirmed no leaks (2026-07-26) | ✅ ioc_limit (2026-07-26) | ❌ H2 negative (2026-07-26) | ❌ fails 3-tick (2026-07-26) | ⚠️ n=70 combined / n=21 MNQ thin (2026-07-26) | not decomposed | Research only; no execution authority | **WAIT** |
| VWAP Rejection | ❌ | Partial | ❌ | ❌ | ❌ | ❌ | — | not decomposed | No execution authority | **BROKEN — unreachable predicate** |
| ORB Breakout (MNQ) | ✅ | ✅ | ⚠️ Pine stop offset stale, see profile | ✅ isolated ioc_limit both exits (2026-07-26); audit: 11% IOC fill on n=710, PF 0.59 | ❌ H2 washout both exits (2026-07-26); audit resting-fill bracket H1/H2 both negative | ❌ fails 1-4 tick both exits (2026-07-26); audit 3-tick PF 0.55 | ⚠️ n=25 thin (2026-07-26); audit n=710 raw / 226 bracket-resolved — no longer thin, and negative | `SIGNAL_NOT_DIRECTIONAL` — 0/4 horizons positive; plan-fill artifact +$23.0k; frozen engine halts 2026-03-16 exactly as the 2026-07-26 closure recorded | Direct strategy retired from executable book; derived evidence lanes are separate | **BROKEN — negative evidence** (upgraded from WAIT 2026-09-07) |
| Transition failed-breakdown reclaim (MNQ/MES, shadow) | ✅ objective predicate in the audit script (`scripts/edge_decomposition_audit.py`); shadow detector `_failed_breakdown_reclaim` in `strategy/shadow_setups.py` (#492, 3 unit tests) | ⚠️ research/shadow only | n/a — never executable | ✅ resting + IOC (audit) | ❌ H1/H2 both negative on the full corpus | ❌ 3-tick PF 0.73 | ✅ n=3,292 MNQ full corpus; 299 MNQ / 405 MES re-anchored audit sets | `BRACKET_DESTROYS_EDGE` — weak drift (best t 1.86) → PF 0.80, −$10,768; 91% fail R:R, 83% WEAK/C, RANGE-conditioned so always fails `require_trending_condition` | Shadow observation only; no execution authority | **BROKEN — no path under the documented bracket** |
| PDL Reclaim | ✅ | ✅ | Partial | ✅ | ❌ too thin | — | ❌ n=13 | — | Research only | **RESEARCH ONLY — undersample** |
| PDH Reclaim | ✅ | ✅ | ✅ | ✅ | ❌ both halves neg | ❌ | ✅ n=67 | — | Retired | **RETIRE** |
| ICC (all variants) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY** |
| ICT — FVG | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY** |
| ICT — Order Block | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY** |
| ICT — Liquidity Sweep | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY** |
| 7HR Sweep | ❌ no source material | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY — undefined** |
| FOMC | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ n=16 | — | Research only; no execution authority | **RESEARCH ONLY — not portable** |
| Main Combos (naked) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | — | — | Research only; no execution authority | **RESEARCH ONLY — negative without context** |
| IPC Short | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ n=1615 | — | Retired | **RETIRE — fat tail artifact** |
| Structural Level Fade | ✅ | ✅ | ✅ | ✅ | ❌ both neg | ❌ | ✅ n=3396 | — | Retired | **RETIRE** |

---

## Demo execution routes (no verdict)

> **Two-setup Tradovate DEMO lane (PR #1294, merged into `main` at `a84d433` on 2026-11-19, not deployed, disabled by default).** A guarded DEMO order route for the shadow setups `strat_22_continuation` and `ema_pullback_trend` on MES/MNQ: 1 contract per order, flat 09:30-11:05 ET (bar start), entries 11:05-15:45 ET, up to 3 per market including 4HR, $200 stop-risk cap, $1,000 gross-loss daily budget, own evidence directory `two_setup_demo/` with `promotion_path=false`. **This route assigns no evidence verdict and changes no row above.** Both setups remain rejected as candidates by the #911 family audit (2026-09-22, see Pending Research). Runtime enablement is box/config truth. Design and limits: `docs/two-setup-demo-lane.md`.

---

## Detailed Strategy Profiles

---

### ORB Reclaim — current/first_cross
**Verdict: BROKEN — negative evidence**

> **Forward A/B note (2026-09-24):** both `orb_reclaim` arms of
> `forward_ab_2026_08_v1` are dead — `orb_reclaim` is not in `enabled_concepts`,
> so they have recorded only 2 rejected candidates each and can never reach the
> campaign gate.

- Binding evidence: PR #368 isolated the currently implemented `first_cross` rule on its own account under IOC-faithful execution.
- Result: n=38 resolved, net −$213.74, PF 0.858; MNQ −$164.44 and MES −$49.30.
- The strategy's own drawdown breaker stops the second half; the older MES PAPER PROOF / MNQ PROMISING figures are superseded for the executable rule.
- **Edge decomposition (2026-09-07, #483):** `SIGNAL_NOT_DIRECTIONAL`. Next-bar-open control is flat for MNQ (best t 1.19, 2/4 horizons) and negative at every horizon for MES (t −2.81 at 30 min). Filling at the plan level instead of a resting order at that level accounts for **+$20,680 (MNQ) / +$9,839 (MES)** of the historical positives; with honest resting fills the documented bracket is PF 0.78 / 0.89 on n=459 / 432 before any gate. The gates admit 90% / 79% of candidates and the admitted set is still negative; the isolated frozen engine trips its own breaker on 2025-12-11 for MES, the same date #368 recorded. There is no edge for the architecture to be removing.
- Runtime enablement is a separate deployment fact and must be read from the actual box/config; this document does not infer current runtime posture from the evidence verdict.

---

### ORB Reclaim — V4-R candidate
**Verdict: WAIT**

- Preregistered PR #368 variant: New York + prior rejected-high/low context.
- Result: n=31, PF 1.338, +$449.37 aggregate, but H2 was −$451.20 and one month carried 70.6% of net P&L.
- It failed the frozen H2 and concentration criteria. Do not iterate another variant from the same corpus without new evidence.

---

### 4HR Re-Trigger
**Evidence verdict:** MNQ broad evidence **WAIT**; MNQ treatment/continuation subset **OVERFIT**; MES **BROKEN**  
**Execution posture:** MNQ hypothetical paper + guarded DEMO evidence / observation treatment only, with real-account execution blocked by current risk constraints; MES parked / no execution authority. Unchanged on 2026-11-09.

- **2026-11-09 evidence note:** the 4HR Re-Trigger MNQ treatment/continuation subset is **OVERFIT**. The broad 4HR MNQ evidence verdict is **WAIT**. Execution posture is unchanged. The 2026-11-09 falsification report is kept private and is not committed. The slice-success trial for 60M 3-2-2 has run and its result is OVERFIT (AFS-0677); it does not promote or demote 4HR. Broad 4HR MNQ stays **WAIT**.

- Binding full-engine audit: PR #372.
- MNQ: the prior 80-fill standalone population collapses to 1/81 real fills through `ReplayEngine -> DecisionEngine -> RiskEngine -> PaperBroker`, including the hypothetical parity-defect ceiling pass.
- MES: ceiling improves 7 to 12 fills out of 76, PF 1.854, but H2 is −$273.75 versus H1 +$655.00.
- Legitimate preserved gates, not a parity patch, explain the MNQ collapse. No strategy/risk widening is justified by this evidence.
- **Edge decomposition (2026-09-07, #483/#484):** MNQ is `RISK_GATES_REMOVE_EDGE`, and the verdict wording changes from "executable form" to "system risk constraints" because the audit located the loss precisely. Raw signal positive at all four horizons (EOD t 2.49); documented bracket reproduces #334 to the cent (+$3,069.60 / PF 1.774, H1 +$1,794.80 / H2 +$1,274.80); production IOC over all 81 candidates fills 44 at PF 2.00 (+$1,731.86) and survives 3 ticks (PF 1.94). Structural gates then admit 4 of 81 — 75 exceed the 120-tick cap (median stop 254 ticks) and 61 fall under 2.0 R:R (median 0.94) — and the rejected 76 carry **+$3,076 / PF 1.80, positive in both halves**. The isolated engine reproduces #372's 38/23/11/8/1 dispositions exactly; the single approved trade is `ENTRY_NOT_FILLED` under production IOC. A true one-gate ablation (#484, correcting the same-day ablation doc) admits 12 candidates / +$1,846 bracket without the stop cap and only 4 without the trending gate: **the stop-width cap is the binding gate**, the trending gate is a good filter in isolation (its 38 rejects are −$824.74 / PF 0.70). #372's concentration caveat on those 12 (99.8% of profit in two months at ~2.7× the policy stop) still stands. The real-account sizing/stop-budget policy conclusion still stands. **However, the 2026-09-18 trigger-timing audit supersedes the claim that no fill/parity study remained:** the strategy rule is a level touch, while the old executable path recognized that touch only after a completed 5m bar. A causal pre-armed touch A/B remained positive after 1/2/3-tick stress, so trigger-time parity is now a separate evidence requirement from the risk-budget question.
- MES under the same waterfall: signal weak (best t 2.04, 3/4 horizons), bracket PF 1.07 with H2 −$634.99, IOC over all candidates negative (PF 0.75). Mechanically `RISK_GATES_REMOVE_EDGE`, but there is no edge behind the gates to recover; BROKEN / WAIT stands on the signal's own merits.
- **Policy decision (2026-09-07, Option B+):** MNQ parked as incompatible with the current account size — median stop 254 ticks = $127 = 8.5% of $1,500 per contract; 9 of 31 bracket losses exceed the $150 daily floor. Not tradeable below **$4,000 real equity** (5% rule on the 2026-09-07 400-tick / $200 reopening cell, the cell that keeps essentially all of the bracket P&L: 63 admitted, +$3,111, PF 2.22; with R:R ≥ 1.0, 36 admitted, +$3,077, PF 3.13, both halves positive). That $4,000 / 400-tick pair was the 2026-09-07 reopening cell, and the 2026-09-08 amendment then narrowed the paper lane to 300 ticks / $150 with a $300 lane daily-loss floor. On 2026-10-09 the active hypothetical `wide_stop_4k` lane was restored to **400 ticks**, minimum R:R 1.0, and a **$400** lane daily-loss (`context/wide_stop_ledger_paper.py:83-88`). The demo order cap remains 300 ticks (`context/wide_stop_execution.py:33-40`). Global cap and R:R unchanged. Stays out of `enabled_concepts`; the hypothetical-$4k ledger is the paper-lane contract, not executable authority. Re-open on any of: real equity ≥ $4,000; ≥ 40 IOC-filled forward trades with both halves positive and top-3-month concentration < 60%; shadow n ≥ 120. See `docs/wide-stop-day-strategy-policy-options-2026-09-07.md`.

---

### 12HR Miyagi
**Evidence verdict:** **WAIT**  
**Execution posture:** research/shadow only; a research detector, not executable or promotable under current account and runtime constraints; parked; not wired into `signal_engine.py`. Nothing is activated.

- Binding causal-stop closure: PR #366.
- The earlier PF/P&L study used a stop-reference formula with a confirmed lookahead defect.
- With the causal stop corrected, MNQ 0/8 and MES 2/10 historical trigger events fit the account's existing `max_stop_ticks` risk cap.
- The cap was independently confirmed as an intentional account risk control and is not widened here. Any bounded-stop Miyagi idea would be a new strategy variant requiring new evidence.
- **Edge decomposition (2026-09-07, #483):** MNQ is `RISK_GATES_REMOVE_EDGE` — the 8 causal-stop triggers carry direction (t 2.67 at 120 min, 4/4 horizons), the documented bracket keeps it (PF 2.85, +$525.91), IOC fills 5/8 at PF 2.36, and 8/8 fail both the cap (median 564 ticks) and R:R (median 0.50). MES is `SIGNAL_NOT_DIRECTIONAL` (best t 0.84, bracket PF 1.09). Both samples are far too small for any directional conclusion; the MNQ result only says the family behaves like 4HR and 3-2-2, not that Miyagi has a proven edge. Verdict unchanged.
- **Policy decision (2026-09-07, Option B+):** MNQ parked with the family — median stop 522 ticks = $261 = 17% of $1,500 per contract; not tradeable below **$6,000 real equity**. Included in the hypothetical-ledger forward lane as a shadow member only (n=8 supports no cell). Global cap unchanged. See `docs/wide-stop-day-strategy-policy-options-2026-09-07.md`.
- **Gate attribution (2026-09-07, `docs/miyagi-mnq-gate-attribution-2026-09-07.md`):** per-candidate table for the 8 MNQ causal-stop triggers (2024-08-22 → 2026-02-11): 8/8 fail `rr_below_minimum` (R:R 0.28–0.83), 8/8 fail `stop_too_wide` (140–805 ticks), and **6/8 also fail `MARKET_CONDITION_NOT_TRENDING`** — so even a family stop budget would admit at most the two TRENDING candidates. All eight grade confluence A/A+; confluence is not the failure point. `strat_12hr_miyagi` exists only as a research detector (`research/detector_12hr_miyagi.py`) — it is not wired into `strategy/signal_engine.py` and is not an enabled concept, so no full-engine journal result can exist without inventing strategy logic. Realistic IOC ceiling 5/8 fills, +$266.60 / PF 2.36 at 1 tick, but H1 −$58.44 / H2 +$325.04 — fails chronological-half stability like the bracket (H1 −$56.42 / H2 +$582.33).
- **2026-09-19 causal replay follow-up:** the post-#776 frozen corrected population still had a separate trigger-bar identity defect: `replay_12hr_miyagi_honest_fill.py` excluded the entry bar from stop/T1 resolution even though the written rule makes the fixed stop active immediately. A preregistered same-population audit changes MNQ 2024-09-18 from TARGET to pessimistic same-bar STOP. At 2 ticks the corrected MNQ result is 8 fills, 6W/2L, +$425.33, PF 2.322, H1 +$291.82, H2 +$133.51 (H2 only one fill). MES final P&L is unchanged. See `docs/futures-causal-mechanics-audit-2026-09-19.md`.
- **2026-09-24 evidence note (Operator ruling AFS-0063):** inventory label **WAIT**. PROMISING BUT UNPROVEN was the prior repo label; the AFS ledger records no Operator ruling that set it. #1023's RETIRE rests on an unreproduced handoff-log row. Three of its figures reproduce from the committed 2026-09-19 JSON: 8 MNQ / 10 MES fills; 0/15 MNQ stops within 120 ticks; largest win / net 0.537 MNQ and 0.711 MES. Its p=0.212 and "0/34 reached 2R" need 5m bars that are not in git, and a null method and seed that are not committed in this repo. The #776 lookahead fix holds. RETIRE ("negative/superseded evidence with no approved recovery path") fails because every committed corrected version is net positive at 1-4 ticks. PROMISING ("positive evidence exists, but validation is incomplete") is not supported: MNQ 8 fills, t=1.02; MES 10 fills, t=0.61. Win rates are not significantly above the per-trade geometric breakeven including costs (MNQ 65.8%, MES 73.2%): MNQ 75% (6/8), MES 70% (7/10). The MES win rate is not above 73.2%, and the gap is not significant. There are 18 fills on 14 distinct dates. WAIT ("insufficient evidence or an unresolved prerequisite blocks a stronger evidence classification") is met: insufficient evidence plus unresolved prerequisites. OPEN ITEMS: (a) Stop-anchor replay defect, VERIFIED: the 09-19 replay (`research/replay_12hr_miyagi_honest_fill.py` with `research/detector_12hr_miyagi.py`) uses the 09:30 stop reference (08:00-09:00 bar) as the executable stop for every entry. `12HR_Miyagi_Rules.md` section 6 governs, requiring the most recently completed 60-minute candle before entry, and 5/8 MNQ and 8/10 MES fills enter at or after 10:00 ET. (b) The section 13 weekly Signa gate is unimplemented in the detector and replay. The label will be revisited after a rule-faithful replay-fix re-run. That re-run uses the entry-time stop and either the Signa gate or a disclosure of its absence. Miyagi stays a research detector. Nothing is activated.

---

### 60M 3-2-2 First Live
**Evidence verdict:** **OVERFIT** (slice-success trial, AFS-0676/AFS-0677; Imani's ruling AFS-0678). Was PROMISING BUT UNPROVEN (AFS-0523) before 2026-11-11.  
**Execution posture:** hypothetical paper + guarded DEMO evidence; parked for real-account execution under current risk constraints. Unchanged on 2026-11-11. Shadow collection (the `wide_stop_6k` paper lane and the 1m observer) keeps running until the next authorized release and feeds no decision (AFS-0678); that it is running on the box is UNVERIFIED from this checkout.

- **2026-11-11 result (trial `T-2026-11-11-prereg-322-afs0523-slice-success-2026-11-11-01`):** NQ 2010-2019 FAIL (lost money, net −$194.18, 66 fills); MNQ 2019-2024 WAIT_CI (net +$223.38 on 44 fills, not statistically significant; worst loss −$205.98, over the $150 limit, so UNSAFE at current sizing, a label only). Combined FAIL, verdict OVERFIT. Each slice ran once (honest IOC at 3 ticks, run commit `1f55786e`, evaluator sha256 `68a5f013…e07e`). Evidence: PR #1289, merge `199e3243`; combine artifact `docs/research-evidence/T-2026-11-10-prereg-322-afs0523-oos-structural-2026-11-10-01/slices/combine.attempt-01.json` (sha256 `c57501cf…940b`); ledger COMPLETED line for the trial. Claude's independent recompute matched (AFS-0677). Known limits: 4 NQ invalid non-gap entry brackets; the SLICE lines carry `prereg_commit` null.
- **Closed in its current form.** Any 3-2-2 variant needs a new preregistered trial, counted in the `mnq_322_first_live` family tally in `docs/research-trial-ledger.jsonl` (4 ledgered trials plus 3 pre-ledger attempts so far). OVERFIT here is an evidence classification, not a trading rule: no promotion, no tuning on the scored slices, and nothing in this change enables or disables any lane.
- **Scoring is on in source and has been used once.** `SLICE_SCORING_AUTHORIZED = True` on main (`research/afs0523_322_repro_wrapper.py:78`, flipped by #1280, `5381f038`). #1285 (`1f55786e`) fixed the clean-checkout check so the second slice could run. Both slices ran once under the GO in AFS-0665. They are not to be rerun.
- **Older readings are superseded.** Notes below that say PROMISING BUT UNPROVEN were the label before the slice result. The 2026-11-09 falsification report stays private and is not committed. The corrected headline below (+$2,471.64 on the 34-candidate 2024-2026 population) covers a different window and is not rewritten; the older-slice result above is the later, preregistered test.

- Binding executable-parity closure: PR #367.
- The prior 34-candidate / 21-fill / PF 10.36 study was standalone research and did not exercise the account's real runtime controls.
- Full-engine result: 0/34 real historical candidates reach a fill; even the most favorable parity-defect ceiling still leaves the population blocked by legitimate risk architecture, principally stop width and confluence.
- Do not change those account controls to rescue this strategy.
- **Edge decomposition (2026-09-07, #483):** `RISK_GATES_REMOVE_EDGE`. Signal positive at 3/4 horizons (t 2.06 at 120 min); documented bracket +$2,532.66 / PF 13.6, both halves positive; completed-5m IOC32 gives 20 fills, +$1,859.40 at 1 tick and +$1,838.40 at 3 ticks. Then 34/34 exceed the 120-tick cap (median stop 486 ticks ≈ $243/contract, 16% of the account) and 34/34 fall under 2.0 R:R (median 0.27). The isolated engine rejects 26 at `TREND_STRENGTH_BELOW_REQUIRED` and 5 at `ENTRY_DETACHED_FROM_PRICE` before the cap is ever reached, so the cap is the second wall, not the first. n=34 remains too thin for validation.
- **Trigger-timing A/B (2026-09-18, `docs/322-trigger-timing-ab-2026-09-18.md`):** the rule-defined First Live break is materially earlier than the completed-5m order clock. At the crossing-bar close, 13/34 candidates were >32 ticks adversely detached (median 9, p90 176, max 444). A causal pre-armed stop-entry on the same frozen 34 candidates produces 33 fills / 33 resolved wins / one bracket-invalid no-fill and **+$2,709.66 at 3 adverse ticks**, with H1 +$1,366.34 and H2 +$1,343.32. Twelve resolve on the trigger bar; all twelve have open → trigger → target causally ordered and zero touch both stop and target. Timing classification: **TIMING EDGE SURVIVES / PROMISING BUT UNPROVEN**. This supersedes completed-5m IOC as the final timing model but does not change the account-risk verdict. The +$2,709.66 / 33-0 figures in this bullet are dated provenance; see the corrected headline below.
- **Corrected headline (2026-10-04, `docs/322-corrected-eod-rerun-erratum-2026-10-04.md`, trial `T-2026-10-04-prereg-322-corrected-eod-rerun-2026-10-04-01`):** same frozen harness, population, and corpora re-scored with the #1057-fixed resolver. Pre-armed First Live 34 candidates / 33 fills / 32 resolved / 32-0, **+$2,471.64 at 3 adverse ticks**, H1 +$1,128.32 / H2 +$1,343.32; one row (2025-01-20, MLK early close) moved from an evening-bar `TARGET_HIT` to `EOD_BAR_MISSING` under #1057; every other row byte-identical. As of 2026-10-04 the evidence verdict stayed **PROMISING BUT UNPROVEN** (superseded 2026-11-11 by OVERFIT, see above); execution stays **HOLD / PARKED**; prospective 1m-observer evidence 0 arms / 0 touches; $6,000 real-equity threshold and risk architecture unchanged. No second rerun authorized.
- **Policy decision (2026-09-07, Option B+):** parked as incompatible with the current account size — median stop 472 ticks = $236 = 16% of $1,500 per contract; every loss exceeds the $150 daily floor; the R:R floor cannot be kept in any form (median 0.24, 0% ≥ 2.0). Not tradeable below **$6,000 real equity** (5% rule on the 600-tick / $300 family cap: 24 admitted, +$1,790, PF 9.9 — a 1-loss artifact until ≥ 5 losses are observed). Global cap and R:R unchanged. Stays `SHADOW_ONLY`. The forward lane exists in source as `wide_stop_6k` at a $5,000 simulated balance, and both 3-2-2 and Miyagi are shadow-only on it (`context/wide_stop_ledger_paper.py:93-108`). Re-open on: real equity ≥ $6,000, or shadow n ≥ 60 with ≥ 5 losses observed. See `docs/wide-stop-day-strategy-policy-options-2026-09-07.md`.
- **Gate attribution (2026-09-07, `docs/322-mnq-gate-attribution-2026-09-07.md`, `scripts/322_mnq_gate_attribution_2026-09-07.json`):** same 34-candidate population and engine assumptions as the audit, with the bracket P&L split by first engine blocker: `TREND_STRENGTH_BELOW_REQUIRED` 26 candidates (25W / 1L, +$1,998.52), `ENTRY_DETACHED_FROM_PRICE` 5 (+$125.08), `MARKET_CONDITION_NOT_TRADABLE` 1 (+$302.02), `WEAK_BAR_CLOSE` 1 (+$99.02), `RR_BELOW_MINIMUM` 1 (+$8.02) — the groups sum to the +$2,532.66 documented bracket, so the edge is not a residual of any one gate. Structurally 34/34 fail both R:R and the cap (stop p90 878 ticks, max 1,471); both floors-off and frozen engine runs approve 0 and fill 0. Time-exit controls positive at 30/60/120 min (mean MFE 72–126 pts against MAE 44–72 pts), EOD flat. The doc's verdict — BROKEN FOR CURRENT SYSTEM RISK CONSTRAINTS / HOLD, no cap raise, no trend-gate weakening, no separate execution path — is consistent with Option B+.

---

### Six-micro daily TSMOM
**Evidence verdict:** **NOT CLASSIFIED** (no AFS ruling assigns a verdict; the 2026-10-18 retirement below is the recorded decision)  
**Execution posture:** retired 2026-10-18 as ABORTED/NOT_RUN. Not a strategy failure. Do not restart the timer from this inventory.

- **Ruling reference.** The Operator retired this lane on 2026-10-18 as ABORTED/NOT_RUN, DONE / DO NOT REDO, not a strategy failure. The AFS ledger records that decision in AFS-0313 (correction note), and PM QA reviews restate it in AFS-0317, AFS-0321 and AFS-0322; no AFS entry carries the Operator's 2026-10-18 ruling as its own entry. No AFS entry assigns the evidence label WAIT to this lane: **not classified**. Do not read the WAIT label as evidence about the strategy; 0 of 40 round-turns were collected.
- Trial `T-2026-10-10-prereg-six-micro-daily-tsmom-forward-2026-10-10-01` (`docs/prereg-six-micro-daily-tsmom-forward-2026-10-10.md`). Paper ledger only. The single look was 40 combined round-turns. The proof comment records 0/40 and retirement on 2026-10-18 (`ops/forward_lanes_daily_proof.py:29`, `:253-254`). The closeout says the same and says this is not a failed strategy result (`docs/afs-repo-readonly-closeout-2026-10-19.md`).
- This `main` ledger still has only PLANNED and RUNNING lines for that trial (`docs/research-trial-ledger.jsonl` lines 22-23). Commit `0a8ddfea` appended an ABORTED / NOT_RUN line and is not an ancestor of this `main`. This inventory does not append a ledger line.
- Polygon access is recorded as ended 2026-10-18 in that same off-main commit (operator-reported subscription cancellation). The collector still imports `sources.polygon_client` (`research/six_micro_daily_tsmom_collect.py`). The live vendor account is UNVERIFIED from this checkout. No P&L is stated here.

---

### Trend R3 forward variants (CONTROL_R3_v2, V-A, V-B, V-C)
**Evidence verdict:** **NOT CLASSIFIED** (no AFS ruling assigns a verdict; the variants are a specification plus an inactive shadow logger)  
**Execution posture:** shadow source only. NOT_ACTIVATED. #1253 does not change any other row's verdict.

- **Ruling reference.** No AFS entry classifies this row's evidence verdict: **not classified**; RESEARCH ONLY records that the variants are a specification plus a shadow logger with no forward rows. The shadow-only build was authorized by Operator GO AFS-0480/AFS-0485 (cited in AFS-0487), reviewed in AFS-0487, and the merge and NOT_ACTIVATED state were verified in AFS-0492. Related but not a classification of this row: AFS-0440 (Strategy Lab, 2026-10-28) audited the `trend_daily_v1` paper lead built on the same frozen rules file (`FROZEN_RULES_R3.md`, sha256 `5b00285c…`) and gave that lead an OVERFIT verdict; that is a Strategy Lab audit, not an Operator ruling, and it does not set this inventory row.
- Merged in #1253 at `4f9869f` (2026-11-06). The driver is `research/trend_r3_forward/trend_variants_shadow.py`. `VARIANTS_START` is None (`:48`). When it is unset the driver prints `NOT_ACTIVATED` and writes nothing (`:751-752`).
- The written later test uses two-sided alpha 0.0167 for V-A, V-B, and V-C (`:21-22`). That sentence is a specification, not a result. Design and holdout P&L are not in this repo (UNVERIFIED). No order path.

---

### VWAP Hold — MNQ NY
**Verdict: BROKEN — negative evidence** (downgraded from PROMISING BUT UNPROVEN, 2026-09-07)

> **Forward A/B review (2026-09-24, `forward_ab_2026_08_v1`):** the control arm
> (15m NY, canonical resting entry) met the campaign gate (41 resolved fills,
> 22 candidate days) and is **negative: −$310.84, PF 0.52, H2 −$356.58 with 0
> wins in 21** — confirming BROKEN; no promotion. The modified arm (5m) is
> +$698.95 as booked on 22 fills / 13 days (gate not met) but is **not a matched
> comparison** (4 of 70 events paired; different sessions). Its fills are booked
> when the confirmation bar closes but **priced at VWAP − 2 ticks, not at that
> close** — a median of about 2R above the market for these shorts; IOC at that price
> fills 0 of 22. Re-scored at the next 5m open (2026-09-24): +$413.12, PF 2.24,
> top 3 trades 85% of net, and −$134.06 if the nominal 7.5-pt risk is kept.
> WAIT; read the arm on honest fills only, and a fair A/B needs a new prereg. See
> `docs/futures-current-status-2026-09-22.md`.

> **Reconciliation (2026-09-07, `docs/vwap-hold-reconciliation-2026-09-07.md`,
> `scripts/vwap_hold_reconciliation_2026-09-07.py`):** the 2026-07-26 NY-only
> `ioc_close` cell was reproduced field-for-field from the committed package
> code and JSON, then re-run with only the population and the fill reference
> varied, on the same 5m corpus and the same exit engine. Three results:
> (1) the replay's `ENTRY_DETACHED_FROM_PRICE` gate — which rejected 1,598 of
> the 1,609 non-approved `vwap_hold` rows — is why the audit's ungated
> predicate filled 6–8% and the approved arms 42–51%; it selects a weakly
> positive subset (next-bar control t ≤ 1.9 on all 348) from a directionless
> one, but that subset is **not NY-specific** (non-NY approved t 1.69 vs NY
> 1.47). (2) Journal `bar_ts` is the 15m bar's open; the replay engine and
> production fill at the **decision bar's close** (`replay/replay_engine.py:755`),
> which is the arrival 5m bar's *open*. The package's canonical `ioc_close`
> fills at that arrival bar's **close — five minutes after the IOC would have
> been sent**. Under the decision-bar reference the NY-only static 2-tick cell
> is **35 fills, −$326.92, PF 0.49, both halves negative** (arrival-close:
> 55 fills, +$458.80, PF 2.18); the package's own `ioc_open` leg (−$143.92,
> PF 0.74) already showed this. Runner under the honest reference: −$3.26 /
> PF 1.00. (3) Neither the pre-2025-07 nor the audit-window period rescues it.
> The 2026-07-26 "`close` is canonical" decision was right about production
> and applied to the wrong bar. Exit-mode and sample-expansion items below are
> moot; the notes are kept as provenance.

> **Edge decomposition note (2026-09-07, #483):** the raw `_try_vwap_hold`
> predicate, run over the full corrected 15-minute corpus with no session or
> quality gate (n=4,579 candidates, all sessions), is
> `SIGNAL_NOT_DIRECTIONAL`: next-bar-open entry with no stop is positive at
> only 1 of 4 horizons (best t 1.18), and filling at the plan level instead of
> a resting order at VWAP − 2 ticks accounts for **+$102,862** of historical
> P&L — the largest fill-assumption artifact of any lane. With resting fills
> the documented bracket is PF 0.67 (−$3,942.70, n=815), both halves negative;
> structural gates admit 88% and the admitted set is PF 0.65; production IOC
> fills 6–8% and the filled set is PF 0.79. The isolated engine (122 approved,
> 28 filled, −$118.92) is the all-session gated population on the 313-day
> corpus, **not** the NY-only 348-arm `ioc_close` population the 2026-07-26
> re-scoring used, so this is not a re-verdict of that canonical cell. But the
> two results cannot both describe a tradable edge without an explanation:
> either the NY-session + trend-DOWN + Strat-context gating is doing all the
> selection work on a predicate that carries no direction on its own, or the
> ~55-fill NY-only cell is the small-sample / winner-concentration effect its
> own note already flags. Reconciling them (same corpus, same IOC reference,
> NY-only vs all-session, gated vs raw) was the blocking item for this lane —
> **done 2026-09-07, see the reconciliation note above: the NY-only cell does
> not survive the production-faithful fill reference.**

> **IOC re-scoring note (2026-07-26, `VWAP_HOLD_IOC_CLOSE_RESCORING_2026-07-26.md`,
> amended same day — see the NY-only correction note immediately below)**:
> the operator decided the open-vs-close IOC reference-price question flagged
> below: **`close` is canonical** (matches `webhook/runner.py`,
> `execution/mnq_strat_evidence.py`, `replay/replay_engine.py`, and
> `execution/paper_broker.py`'s own docstring — `open`, what PR #307 shipped,
> is now superseded/deprecated as the evidence-of-record). The locked
> 348-arm population was independently re-verified (sha256
> `18cbbc8427b8afc462b1145347125ae45bb2b6af97f4ef9f374a10565a96d880`, exact
> match) and the `ioc_close` matrix (already present in
> `scripts/vwap_hold_evidence_package_results.json`, generated by the
> evidence-package's pre-existing `field="close"` sensitivity path) was
> independently reproduced field-for-field with no discrepancy. This
> 348-arm figure is **all-session (london+new_york+asian) — see the
> amendment note below for why it is provenance context, not the canonical
> evidence**.

> **NY-only correction note (2026-07-26, same-day amendment)**: the
> strategy is **"VWAP Hold — MNQ NY"** — `risk_rules.yaml`'s global
> `allowed_sessions: [new_york]` gate means only New York-session signals
> were ever live-eligible. The 348-arm population above is only 30.7% NY
> (107/348; `{london: 145, new_york: 107, asian: 96}`) — the blended
> headline was materially diluted by 69.3% of signals that could never have
> executed live. **The canonical evidence is the NY-only subset: n=107
> armed, ~55 filled/resolved per exit mode** (not 146, not 348 — stated
> prominently per operator instruction). Recomputing the identical 9-cell
> `ioc_close` matrix on this NY-only subset (same unmodified fill/exit
> functions, same 1/2/3-tick cost sweep): **all 9 cells still pass
> both-halves-positive at every cost tier**, and PFs are numerically
> *higher* than the blended figures (static PF 2.18-2.30, runner PF
> 3.08-3.37, partial PF 2.96-3.10 vs blended's 1.63-2.24) — but this is a
> smaller-sample effect, not a stronger edge, confirmed by winner
> concentration: **runner exit's top-5 winners account for 71.2% of net P&L
> at 2-tick** (from just 31 total winners) — materially worse than the
> blended figure (49.3%) and worse than the already-flagged 60M 3-2-2
> precedent (54%). Static and partial are also elevated (53.6% and 57.4%
> top-5 respectively) though less severely. Non-NY (london+asian, n=241)
> does **not** clear both-halves-positive at 2-tick for any exit mode —
> confirming the NY subset was being diluted, not inflated, by the blended
> figure, but also confirming the edge (such as it is) is genuinely
> NY-specific, not a broad all-session phenomenon. Full 9-cell matrix, H1/H2
> splits, and concentration tables for both populations are in the amended
> re-scoring doc. **Verdict remains PROMISING BUT UNPROVEN** — the NY-only
> picture does clear walk-forward/honest-fill/slippage at every cost tier,
> which is what keeps this above WAIT, but the ~55-fill sample and the
> concentration findings (especially under runner) are real, not cosmetic,
> reasons this does not move to VALIDATED and should not be read as a
> stronger result than the original blended headline implied.

> **Audit note (2026-07-26, `VWAP_FAMILY_SOURCE_OF_TRUTH_AUDIT_2026-07-26.md`)**:
> the isolated fill test below is no longer "pending" — it ran (PR #307,
> `4458eff`, merged 2026-07-23) and was followed by a second, more complete
> evidence-package pass in the same doc. Its own conclusion was **HOLD, not
> approve**: market+runner is the strongest cell ($10.30/armed signal, PF
> 1.52, both walk-forward halves positive, n=348), but the IOC leg's
> marketability reference price (arrival-bar open) does not match what
> every production/replay call site actually uses (close) — an
> unresolved discrepancy, not a defect in the test's population (**resolved
> by operator decision as of 2026-07-26 — see the re-scoring note above**).
> The entry definition below is also not actually unclear in code — see
> `strategy/signal_engine.py:2074-2134` (`_try_vwap_hold`), fully specified:
> entry = VWAP − 2 ticks, stop = VWAP + 28 ticks (7pt MNQ), target = 3.0R,
> gated on trend DOWN + (if Strat context present) `two_down` bar type +
> optional BOS/MSS structure confirmation. The master table's "Rules" and
> "Replay parity" cells still read as stale per this note — left unedited by
> both this audit and the 2026-07-26 re-scoring task, which were not
> authorized/scoped to touch those two dimensions; see the full audit doc for
> detail.

- Short-only by design
- NY session only in practice today — not because `_try_vwap_hold` itself
  checks session, but because `risk_rules.yaml`'s global `allowed_sessions:
  [new_york]` applies to every strategy, and the only live-eligible path
  (the `MNQ_VWAP_HOLD_PROOF_MODE` proof-lane exception,
  `context/mnq_vwap_hold_proof.py`) is itself hard-scoped to
  MNQ+vwap_hold+new_york
- Positive result (+$22.72/trade) came from study with different sample, granularity, and exit model vs negative result — not a clean comparison under the *pre-PR #307* studies; PR #307/#308's five-locked-preconditions methodology (same sha256-fingerprinted 348-arm population, both fill legs) resolves this specific concern for the comparisons it covers — see audit note above
- Isolated fill test: **done** (PR #307, `docs/vwap-hold-isolated-fill-model-comparison-2026-07-23.md`) — same 348 signals, IOC vs market entry, static and runner exits, plus a follow-on evidence-package pass adding cost-tier sweep, chronological split, and the open IOC reference-price question
- Entry definition: specified in code, not unclear — `strategy/signal_engine.py:2074-2134`
- IOC reference price: **resolved 2026-07-26 — `close` is canonical**
  (operator decision); `open` is superseded. See
  `VWAP_HOLD_IOC_CLOSE_RESCORING_2026-07-26.md` for the full re-scored
  matrix, concentration, and drawdown figures.
- **Canonical evidence population: NY-only (n=107 armed, ~55 filled/resolved
  per exit mode)**, not the blended 348-arm (all-session) population — the
  348-arm figure is kept as robustness/provenance context only. See the
  NY-only correction note above for why and the re-scoring doc for the full
  NY-only matrix.
- Winner concentration under NY-only is elevated, especially for runner
  exit (71.2% of net P&L from top-5 of 31 winners, 2-tick) — a real
  robustness concern, not disqualifying on its own but weighed explicitly
  against any future upgrade
- Exit mode (static vs runner vs partial): **still unresolved**, a separate
  open question from the IOC reference-price question above — not decided
  by the 2026-07-26 re-scoring or its same-day amendment
- Next: accumulate more NY-session sample (55 fills is thin); pick the
  canonical exit mode for `vwap_hold` (operator decision) — no further
  replay/backtest work is required for the exit-mode call, the full matrix
  already exists for both populations

---

### VWAP Reclaim — MNQ NY (+MES diagnostic)
**Verdict: WAIT**

> **Canonical evidence note (2026-07-26,
> `vwap-reclaim-canonical-evidence-2026-07-26.md`)**: the audit doc's own
> next-step (`VWAP_FAMILY_SOURCE_OF_TRUTH_AUDIT_2026-07-26.md:594-596`) —
> "run a per-strategy walk-forward split of the existing Corpus v1
> `vwap_reclaim` journals" — was superseded by a cleaner method once PR #346
> established the corrected-posture bar for system-level evidence: the
> *existing* Corpus v1 journals are market-fill (not `ioc_limit`), so
> walk-forward-splitting them would not answer the question under the
> posture that now governs. Filtering **#346's own** corrected-posture
> combined-book run to `strategy=="vwap_reclaim"` isn't valid either — it
> yields only 10 attempts / 5 resolved because the account-level 20%
> drawdown breaker halted the *whole book* on 2025-09-08 (MNQ) /
> 2025-12-11 (MES), well before `vwap_reclaim` itself would necessarily
> have stopped trading. That is combined-book contamination, not
> `vwap_reclaim`'s own performance.
>
> This pass instead runs `vwap_reclaim` **isolated** (`enabled_concepts`
> patched to `["vwap_reclaim"]` only, own fresh account, so its own 20%
> breaker — it never actually trips — reflects only its own P&L) across
> the same corrected corpus, `entry_fill_model=ioc_limit`, canonical IOC
> tolerances (MES=16/MNQ=32 ticks), full 2025-07-24→2026-07-23 range, 1/2/3
> -tick slippage sensitivity. `risk_rules.yaml` verified byte-identical
> before/after. **MES was included for evidence purposes only** (production
> disable rationale for MES — a "40% WR" `risk_rules.yaml` comment — was
> already flagged by the audit doc as unsourced/unreproducible; this run
> neither confirms nor refutes that old comment, it is independent, newer,
> honest-fill evidence on a different corpus/timeframe). **No enablement,
> no runtime/config/Pine change of any kind.**
>
> **Result: combined (MNQ+MES) 136 attempts, 70 fills (51.5%), 70 resolved,
> 0 open, 37.1% WR, net after commission +$160.71, PF 1.074** — thin
> positive at 1-tick, but fails on three independent grounds: (1) **H2 is
> negative** (H1 +$243.10 / H2 −$82.39) — fails both-halves-positive
> walk-forward; (2) **MNQ alone is both thin and negative** (n=21, net
> −$66.32, PF 0.802) — the entire positive edge is carried by MES, which is
> not what the Master Table row tracks and is not currently live-eligible;
> (3) **fails 3-tick slippage** (PF drops 1.074 → 1.009 → 0.985 net
> negative across 1/2/3-tick). Quarter breakdown is volatile (Q2/Q3 strongly
> positive, Q1/Q4 strongly negative) — consistent with a thin, not-yet-
> robust sample rather than a stable edge.
>
> Historical n=29 (2026-07-09, MNQ NY) and n=50 (Corpus v1, 2026-07-25,
> market-fill) figures are kept as provenance/context only — neither is
> walk-forward split, both use a different fill model than this pass, and
> n=50 is additionally superseded as combined-book evidence by PR #346.
> Neither should be read as contradicting or confirming this result; they
> are not comparable studies.

- Predicate has the cleanest live/replay/Pine formula agreement of the
  three VWAP strategies (confirmed by the 2026-07-26 audit,
  independently reconfirmed here — zero isolation-leak trades of any
  other strategy appeared in this run's journals)
- LONG only (`state.vwap.reclaimed and state.vwap.holding and
  price_vs_vwap=="above"` + trend UP); entry = VWAP + 2 ticks, stop = VWAP
  − 28 ticks (7pt MNQ), target = entry + 3.0R
- **Sample now walk-forward split for the first time** (previously: two
  dated point-in-time figures, neither split) — the split is what moved
  this from "thin but unexamined" to "thin and examined, fails on 3
  independent grounds," not a change in verdict (WAIT unchanged)
- MES's production disable rationale remains unsourced/unreproducible
  (unchanged from the 2026-07-26 audit) — this pass's MES evidence
  (n=49, net +$227.03, PF 1.124, carrying the entire combined-book
  positive result) does not resolve that gap, it is simply new,
  independent information; no enablement decision follows from it
- Next: no further work authorized under the evidence-phase standing
  directive; if evidence continues to be sought, more sample (both
  instruments) and resolution of why MNQ underperforms MES here would be
  the open questions — not scoped or started by this pass

---

### VWAP Rejection
**Verdict: BROKEN — unreachable predicate**

> **Audit note (2026-07-26, `VWAP_FAMILY_SOURCE_OF_TRUTH_AUDIT_2026-07-26.md`)**:
> the same-bar-contradiction predicate described below was **fixed on
> `main` by PR #321** (`face9d2`, merged 2026-07-24), which replaced it with
> a causal one-bar-lookback `state.vwap.failed_reclaim` field
> (`strategy/signal_engine.py:2158`). It is **no longer structurally
> unreachable in replay**: `scripts/validation_vwap_rejection.json` records
> 8 resolved arms (62.5% WR, PF 4.432, net $453, all MNQ) from the Corpus v1
> replay run (`docs/corpus-v1-clean-baseline-report-2026-07-25.md`,
> `main@a5434794e`). It remains **unreachable live**: Pine
> (`tradingview/risksentinel_context.pine`) has never sent the required
> `vwap_failed_reclaim` payload field (confirmed via full-history
> `git log -S` search, zero commits ever), so `AlertPayload.vwap_failed_reclaim`
> defaults `False` and the live predicate can never evaluate true. PR #321's
> own merged description states this sequencing was deliberate and flags an
> unresolved operator decision (deploy the corrected Pine script — not yet
> done, no later PR addresses it). n=8 is far too thin to support any
> upgrade even if the live gap were closed. Verdict left unchanged here —
> "BROKEN" overstates the predicate's current mechanical state (it works,
> in replay) but the strategy has no live-eligible path today for an
> unrelated (Pine-side) reason, so no upgrade is credited either; see the
> full audit doc §9 for the reasoning and §11 for the exact pending
> decision.

- Trigger condition **used to require** `state.vwap.reclaimed == True` AND
  `price_vs_vwap == "below"` on the same bar (pre-PR #321)
- These cannot occur together under that old logic: `reclaimed` is only
  `True` on a bar where price has crossed above VWAP, which makes
  `price_vs_vwap == "above"`, never `"below"` — identically in Pine, live,
  and replay (see PR #308, `docs/vwap-hold-vs-vwap-rejection-overlap-audit-2026-07-23.md`).
  **Pine's own advisory `signal_strategy` labeling logic still has this
  exact bug, unfixed** (`tradingview/risksentinel_context.pine:443`,
  `vwap_reclaimed and close < vwap_val`) — cosmetic today only because the
  backend never accepts Pine's advisory bracket when the backend's own
  strategy doesn't independently agree.
- Was confirmed structurally unfireable pre-#321: 0 arms across 622 days of
  the old replay corpus and 0 live occurrences. Post-#321, replay produces
  8 arms (see audit note above); live remains 0 because Pine was never
  updated.
- Does NOT overlap or co-fire with VWAP Hold — that risk was raised in an
  earlier pass of the audit and disproven by the completed reachability
  table; no state exists where both strategies are eligible
- Next: the pending decision is now Pine deployment sequencing (operator
  call, flagged explicitly in PR #321, still open) — not a retire-vs-redesign
  question, since the redesign PR #321 asked for already merged. No
  implementation change made here.

---

### ORB Breakout — MNQ
**Verdict: BROKEN — negative evidence** (upgraded from WAIT 2026-09-07; the
2026-07-26 note below stands as the honest-fill closure that WAIT was based on)

> **Edge decomposition note (2026-09-07, #483):** `SIGNAL_NOT_DIRECTIONAL`.
> The close-confirmed breakout predicate over the full corpus (n=710) is
> negative at all four next-bar-open horizons (best t −0.55), so the 2026-07-26
> WAIT — which left open whether `orb_stop_ticks=48` was miscalibrated for
> honest fills — is answered: no stop width can rescue a signal that has no
> direction on its own. Filling at the plan level accounts for **+$22,954** of
> historical P&L; with resting fills the bracket is PF 0.50 (−$2,427.48,
> n=226), both halves negative. Structural gates admit 96% and the admitted
> set is PF 0.49; production IOC fills 11% and the filled set is PF 0.59
> (3-tick PF 0.55). The isolated frozen engine trips its own 20% breaker on
> **2026-03-16**, the exact date the 2026-07-26 closure recorded. Per the
> verdict taxonomy ("tested and fails honest fill or walk-forward") this is
> BROKEN, not WAIT. The Pine stop-offset parity finding below remains a live
> -path risk independent of the verdict.

> **Canonical evidence note (2026-07-26,
> `orb-breakout-canonical-evidence-2026-07-26.md`)**: the "+$17.40/trade with
> market entry + runner (n=60)" figure this row used to cite traces exactly
> to `docs/orb-breakout-entry-study-2026-07-11.md:27` — but that study used
> `entry_fill_model="market"` (not honest IOC), predates the #338/#339/#342
> replay-engine corrections, and its own provenance note
> (`scripts/ORB_BREAKOUT_ENTRY_STUDY_EVIDENCE_NOTE.md`) says its inputs are
> gitignored/unreproducible from a clean checkout. A later market-fill pass
> (`strategy-validation-pass-2026-07-24.md`) found this same cited edge is
> carried almost entirely by LONG+london (SHORT and NY separately near-
> breakeven-or-negative) — a concentration finding the old one-line summary
> never surfaced. The only post-correction figure before this pass (PR #346)
> was combined-book: the account-level 20% breaker, tripped mostly by OTHER
> strategies' losses, left only n=3 resolved and zero H2 data for this
> strategy specifically.
>
> This pass runs `orb_breakout` **isolated** (own fresh account, `MNQ` only
> — it's disabled for MES in production, "never the validated cell in the
> #236/#237/#238 evidence chain", no rule support or evidence reason to test
> it here), `entry_fill_model=ioc_limit`, canonical `orb_stop_ticks=48`
> asserted, **both static and runner exit on the identical candidate
> population**, 1/2/3/4-tick slippage sensitivity. `risk_rules.yaml` verified
> byte-identical before/after.
>
> **Result: BOTH exit modes are WAIT, decisively.** Combined MNQ, 1-tick:
> 106 attempts, only 25 filled (23.6% fill rate — IOC rarely fills this
> setup), n=25 resolved either way. **Static**: 28.0% WR, net −$343.50, PF
> 0.463. **Runner**: 32.0% WR, net −$372.75, PF 0.381 — runner is *worse*
> than static here (PF delta −0.082), not better; it does not "pass where
> static fails." Both fail every 1-4 tick slippage tier (never PF>1). H2 is
> a complete washout for both (0% WR, PF 0.0, only 5 resolved). SHORT
> direction is disastrous (WR 12.5%, PF 0.158, 100% of net P&L from a single
> winning trade). Top-5 winner concentration is 74-78% on n=25 — thin and
> concentrated. **The isolated account's OWN P&L tripped its OWN 20%
> drawdown breaker on 2026-03-16 for both exit modes** — this is
> `orb_breakout`'s own honest performance halting itself well before
> quarter-end, not a data-sparsity artifact; Q3/Q4 being near-empty is a
> real consequence of the strategy losing badly on its own, not an
> insufficient-sample technicality.
>
> **Material parity finding (reported, NOT fixed in this lane)**: Pine
> (`tradingview/risksentinel_context.pine:419,427`) hardcodes the ORB stop
> offset at a legacy 8 ticks; the Python backend
> (`strategy/signal_engine.py:1899`) reads `risk_rules.yaml`'s deliberately
> widened `orb_stop_ticks: {MNQ: 48}` instead. The backend's Pine-bracket
> -override path (`_apply_advisory_bracket`, `:1036-1112`) has no minimum
> -stop-distance floor — only structural checks — so a live orb_breakout
> alert with a complete Pine bracket would silently replace the wider,
> risk-validated stop with the stale narrower one. Confirmed this does NOT
> affect replay (replay never populates `state.raw`, verified by sampling
> the corpus) — live-path-only risk, flagged for the operator, not touched
> here. Also: `orb_stop_ticks=48` itself was tuned under a 622-day sweep
> that **assumed fills** (risk_rules.yaml's own comment: "Replay = fills
> assumed → live-shadow before trusting") — this pass is the first honest
> -fill test of that exact stop width, for both exit modes, and it fails.

- LONG only reaches marginal profitability territory (still net negative,
  PF 0.64 static/0.53 runner); SHORT is the primary drag
- Fill rate is a separate, compounding problem: only 23.6% of attempts fill
  at all under honest IOC — most of the "candidate" population never
  becomes a real trade
- Runner exit does not rescue this strategy — it is measurably worse than
  static on identical candidates, contradicting the old row's framing that
  runner promotion was the blocker
- Next: no further work authorized under the evidence-phase standing
  directive; if evidence continues to be sought, the open question is
  whether `orb_stop_ticks` itself (48 ticks, tuned under fills-assumed
  replay) is miscalibrated for honest IOC fills — not scoped or started by
  this pass. **Answered 2026-09-07: the signal itself carries no direction
  (see note above), so stop calibration is moot.**

---

### ORB Breakout — inverted (MNQ evidence lane)
**Verdict: BROKEN — negative evidence** (downgraded 2026-09-08; supersedes PROMISING BUT UNPROVEN)

- **Decision-time replay (2026-09-08, `docs/inverse-orb-decision-time-replay-2026-09-08.md`,
  `scripts/inverse_orb_decision_time_replay.py`):** the same 63 arms, same
  frozen contract, but with the arrival price taken at the decision close
  (`bar_ts + 15m`, look-ahead asserted) and every order routed through the
  production `mirror_order()` → `PaperBroker` path with the #508 bracket
  guard: **41 of 63 fills are `ENTRY_BRACKET_INVALID_AT_FILL`; the 22
  admissible fills net +$29.44, PF 1.14, H1 +$75.18 / H2 −$45.74.** No edge.
- **Why the 2026-09-07 canonical proof is retired:** (1) its fill reference
  was the open of the 5m bar at `bar_ts + 20m`, one full bar after the
  decision candle completes — the same arrival-bar look-ahead the VWAP Hold
  reconciliation rejected; (2) 37 of its 57 fills were held beyond their own
  mirrored stop, carrying +$1,087.74 (more than the whole +$1,026.64), each a
  profitable `STOP_HIT` labelled `LOSS`. #505/#506's post-fill decomposition
  (38 rejected / +$1,138.26; 19 admitted / −$111.62) found the second defect
  first; the decision-time replay is the corrected result and the only
  comparison target from here on.
- **Post-fill decomposition (2026-09-08, #505, `docs/inverse-orb-baseline-post-fill-decomposition-2026-09-08.md`):**
  found the geometry defect first, on the retired `+20m` reference — the
  baseline's entire profit sits in the 38 filled arms the production
  `validate_post_fill` **rejects** (+$1,138.26, 38-0 by P&L, 37 exiting
  `STOP_HIT` recorded as `LOSS`); the 19 admissible arms are −$111.62,
  PF 0.53, H1 −$119.82 / H2 +$8.20. The decision-time replay above is the
  corrected result that supersedes it as the comparison target.
- **The n=111 study (#364) is retired on the same grounds.** Its raw rows are
  not on `main` but survive at commit `42a8618` on tag
  `archive/codex-orb-breakout-marketable-limit-inverse-frozen-2026-07-27`:
  66 of 111 fills are bracket-invalid (+$837.32); the 45 valid fills net
  −$91.60, PF 0.83. Its own attribution table put +$819.60 of +$840.10 on
  "fill selection", not direction.
- Tolerance (#502) and bracket recompute (#509) are both settled and moot:
  the defect is the lane's geometry — a plan level plus a mirrored 50-tick
  stop on a breakout confirmation bar whose close is a median 68 ticks past
  that level. The only legitimate future experiment is a bounded-entry
  variant tested from scratch (a new hypothesis, not a repair); not authorised.
- Forward paper arms since the 2026-09-05 epoch: **0**. Any that arrive must
  be scored under the decision-time contract and reported admissible vs
  rejected separately, never against the retired baselines.
- **Status (2026-09-24 read-only audit; operator confirmed the retirement
  stands): RETIRED / BROKEN. Deployment status: NOT ACTIVE. Evidence status:
  ZERO CURRENT VALID FORWARD EVIDENCE.** Nothing can arrive: #517 put MNQ
  `orb_breakout` on `disabled_concepts_per_instrument` and set it
  `SHADOW_ONLY`, the inverse lane only runs after an MNQ `orb_breakout`
  `TRADE`, and `SCHEDULE_MODE=always_on_shadow` refuses every order. The
  `MNQ_ORB_BREAKOUT_INVERSE_*` env pins still on the box are **ACCOUNTING
  ISOLATION ONLY / NOT ACTIVATION** (the epoch pin scopes main-runner risk
  accounting; do not remove it). **DO NOT REACTIVATE WITHOUT NEW PREREG,
  safety fixes, and replay/live parity proof.** See
  `docs/futures-current-status-2026-09-22.md`.
- The cells below are **provenance only**.

- The frozen inverse paper transform mirrors the source `orb_breakout`
  bracket (short where the source is long, stop/target mirrored), 8-tick IOC
  marketable tolerance, static exit; risk and confluence gates evaluate the
  *source* signal, only the broker order is mirrored.
- **Canonical population (re-baselined 2026-09-07):** the 63 approved
  `orb_breakout` `TRADE` rows in `logs/retest_baseline_off/MNQ`
  (fingerprint `f32b1b1d2fd5f5860d476b7c44f479d28abb8dc0445fccc21f8c7f27519e2da2`,
  first arm 2024-08-13, last 2026-05-13), replayed under the frozen inverse
  contract in `docs/inverse-orb-canonical-ioc-proof-2026-09-07.md` /
  `scripts/inverse_orb_canonical_ioc_proof_2026-09-07.json`: 57 fills,
  **+$1,026.64, PF 5.28**, H1 +$546.08 / H2 +$480.56, Asian +$63.62 /
  London +$179.90 / New York +$783.12, max DD $55.90. **RETIRED 2026-09-08** — see the verdict bullets above.
- The earlier n=111, +$745.72 / PF 2.392 study (#364) is **provenance only**:
  it cannot be regenerated from the current canonical journals and is no
  longer the reference for this row's cells. The lane is not promoted on the
  re-baseline — 63 arms is below the 100+ preferred sample and the lane's
  entire evidence lives in the gated set (next bullet).
- **Edge decomposition (2026-09-07, #483):** on the *ungated* 680
  structurally admissible source candidates the inverted bracket is
  `BRACKET_DESTROYS_EDGE` (resting-fill PF 0.21; IOC 101 fills, −$176.98,
  PF 0.86). On the *gated* isolated-engine population (111 approved →
  34 fills floors-off, 80 → 23 frozen) the sign-flipped result is +$292.68 /
  PF 1.62 and +$270.96 / PF 1.98. The gates are doing real selection work
  here — the lane's entire evidence lives in a small gated set — which is
  exactly why n was read as the binding constraint. **Superseded 2026-09-08:**
  n is not the binding constraint; fill admissibility is. The gated positive
  is itself the detached-fill artifact, so the gates were selecting for
  detachment, not for direction. Do not read the ungated negative as a
  refutation, or the gated positive as validation.

---

### Transition failed-breakdown reclaim (MNQ/MES, shadow)
**Verdict: WAIT — repaired baseline fails required robustness** (updated 2026-09-18)

- The documented fixed-R bracket remains **BROKEN**; the 2026-09-07 `BRACKET_DESTROYS_EDGE` attribution still stands.
- Operator-authorized alternate research froze one MNQ/New-York repair: decision-close IOC, 32-tick tolerance, 400-tick planned-entry stop, no economic target, exit after six available 5m bars, 1 contract, $1.48 commission, max 1 open / 3 fills per day.
- The audit-harness defect was fixed: “30m” means six **available** 5m bars, so CME maintenance/weekend gaps do not count as trading bars. The rerun was deterministic.
- Objective sweep/reclaim/hold geometry reproduces the preserved 3,292-candidate population **3,292/3,292 with zero extras**. The legacy `market_condition` label does not; current ReplayEngine labels the same timestamps mostly TRENDING/CONSOLIDATING, so that label is representation-dependent.
- Isolated $8,000 research contract at 1 adverse tick each side:
  - full population: 843 resolved fills, **+$3,337.36**, PF **1.100975**, H1 +$2,863.92, H2 +$473.44, max DD 19.84%;
  - audit population: 73 resolved fills, **+$576.46**, PF **1.152111**, both halves positive.
- Five audit entry discrepancies were exactly ±1 MNQ tick and traced to TradingView-derived planned entry vs Polygon raw-close differences; no drift exceeded one tick.
- **Binding failure — required adverse-slippage stress does not survive on the full population:**
  - 2 ticks each side: +$774.94 / PF 1.035, **H2 −$114.28**, max DD **20.45%**, 20% drawdown halt;
  - 3 ticks each side: +$496.76 / PF 1.023, max DD **20.24%**, drawdown halt.
- Classification: **WAIT — FAILS REQUIRED SLIPPAGE ROBUSTNESS**. Do not increase the hypothetical ledger, weaken the 20% drawdown stop, weaken stress, tune intermediate stops, or use the smaller positive audit set to override the full-population failure.
- No runtime/demo/live activation is justified. PR #659 is archival research only. The existing shadow detector may continue passive collection; no new Transition backtest is the next dependency.

---

### PDL Reclaim
**Verdict: RESEARCH ONLY — undersample**

- +$45.63/trade, PF 4.96 (n=13)
- n=13 is too thin for any directional conclusion
- Keep in observation, do not gate or build lane
- Next: accumulate sample passively through live trading

---

### PDH Reclaim
**Verdict: RETIRE**

- Negative on both MNQ and MES
- No filter or session combination rescues it
- Remove from enabled concepts

---

### ICC / ICT Concepts
**Verdict: RESEARCH ONLY**

See `ICC_ICT_Research.md` for full breakdown.
- ICC is structurally embedded in existing strategies — not a new standalone
- FVG most testable — needs parameter definition first
- 7HR Sweep undefined — no source material
- All concepts blocked on rules definition before any detector work

---

### Retired Strategies

| Strategy | Reason |
|---|---|
| IPC Short | Fat tail artifact — top 10 trades carry entire result, median trade negative |
| Structural Level Fade | Negative all RR buckets, both halves, all sessions |
| PDH Reclaim | Negative both instruments, no rescue |

---

## Pending Research

| ~~**Existing MNQ sustained-trend family audit (#911)**~~ — **CLOSED 2026-09-22 / REJECT — no candidate.** Frozen unchanged run over all 313 canonical days: EMA pullback 461 terminal / -$3,823.28 / PF 0.8587; impulse first pullback 728 / -$2,593.94 / PF 0.8972; Strat 22 continuation 758 / +$3,530.16 / PF 1.1065 with H1 negative; trend consolidation break 484 / -$4,765.82 / PF 0.7487. None cleared the preregistered gate. #910 default-off paper cohort closed unmerged because the prerequisite audit produced no qualifying family. No tuning/session rescue/runtime activation authorized. | — | closed |

| Item | Blocking | Who |
|---|---|---|
| ~~**MNQ sustained trend continuation v1 postmortem (#912)**~~ — **DONE 2026-09-22 / PROMISING BUT UNPROVEN / WAIT.** Exact frozen-head reconstruction matched all original summaries before analysis. Same 36 identities remain positive at 2 adverse ticks (+$559.18, PF 1.7308; both halves positive) and 3 ticks (+$542.18, PF 1.7004; both halves positive), but the original PF >=1.94 and terminal >=40 gates still fail. Winner/loss separation is modest/overlapping; 16/34 terminals reached 2R; 102 stop-cap rejects show the 120-tick cap materially limits participation without proving wider stops profitable. Postmortem ruling: `POSSIBLE EDGE — MECHANISM UNCLEAR`. One discovery-only hypothesis (shallower pullback relative to arm move) may be tested only on untouched/prospective evidence under a new preregistration. #911 inverse follow-up remains deferred because a valid mirrored-SHORT comparator requires a separate research campaign. | untouched/prospective mechanism test if separately authorized; frozen v1 gate remains failed | WAIT |
| ~~VWAP hold IOC reference-price resolution~~ — **done 2026-07-26**, operator chose `close` as canonical; see `VWAP_HOLD_IOC_CLOSE_RESCORING_2026-07-26.md` | — | — |
| ~~VWAP hold exit-mode resolution~~ — **moot 2026-09-07**: static −$326.92 / PF 0.49 and runner −$3.26 / PF 1.00 on the NY-only arms under the decision-bar fill reference; no exit mode has a positive cell to choose | — | — |
| ~~VWAP hold NY-only sample expansion~~ — **moot 2026-09-07**: the ~55-fill cell included 20 fills that exist only under the 5-minute-late arrival-close reference; the honest cell is 35 fills and negative | — | — |
| ~~4HR Re-Trigger completed-5m IOC replay~~ — historical #483 stage reproduced, but **superseded as the final trigger-timing model on 2026-09-18**. Controlled same-81-candidate A/B: old trigger backfill +$2,886.60; completed-5m IOC8 +$1,266.24 / 37 fills; causal pre-armed touch +$1,414.60 at 1 tick and +$1,294.60 at 3 ticks with both halves positive. Next evidence is prospective natural 1m armed-trigger collection, not another retrospective 5m-close baseline. | prospective trigger-time parity | paper/shadow collection |
| ~~Miyagi walk-forward halves + slippage sensitivity~~ — **done 2026-09-07** (#483): MNQ bracket H1 −$56 / H2 +$582, 3-tick PF 2.31 on n=8; MES not directional. Sample too small for a verdict either way | — | — |
| ~~Wide-stop / low-R:R day-strategy risk policy~~ — **decided 2026-09-07: Option B+** (`docs/wide-stop-day-strategy-policy-options-2026-09-07.md`). Global cap and R:R unchanged; 4HR MNQ / 3-2-2 / Miyagi MNQ parked as incompatible with the account size, not tradeable below $4,000 / $6,000 / $6,000 real equity; shadow journaling continues. Re-open criteria pre-registered: real equity ≥ threshold, or ≥ 40 IOC-filled forward 4HR trades with both halves positive and top-3-month concentration < 60%, or shadow n ≥ 120 (4HR) / ≥ 60 with ≥ 5 losses (3-2-2) | — | — |
| ~~**Hypothetical-ledger forward paper lane (B+) build**~~ — **SOURCE CONTRACT RESTORED 2026-10-09.** `wide_stop_4k` is the 4HR paper ledger at **400 ticks** and a **$400** lane daily-loss (`context/wide_stop_ledger_paper.py:83-88`), 1 contract, `ioc_limit` at 8 ticks (`context/wide_stop_ledger_runtime.py:64-65`; `MARKETABLE_TICKS` at `context/wide_stop_ledger_paper.py:50`). The 2026-09-08 300-tick / $150 amendment is historical. The demo order cap stays 300 ticks (`context/wide_stop_execution.py:33-40`). `wide_stop_6k` keeps its name for 3-2-2/Miyagi continuity; the simulated starting balance in source is $5,000 and both members are shadow-only (`context/wide_stop_ledger_paper.py:93-108`). No promotion path. Whether the box is collecting under `WIDE_STOP_LEDGER_MODE=paper_sim`, and whether the demo route is armed, is UNVERIFIED from this checkout. Do not reset the shared epoch merely for cleanup. | — | source contract; box collection UNVERIFIED |
| ~~VWAP Hold reconciliation~~ — **done 2026-09-07** (`docs/vwap-hold-reconciliation-2026-09-07.md`): the detached-entry gate selects a weakly positive, non-NY-specific subset; the NY-only cell's positive sign came from filling at the arrival bar's close, 5 minutes after the decision-bar close that replay/production use; under the honest reference it is 35 fills, −$326.92, PF 0.49, both halves negative. Verdict → BROKEN — negative evidence | — | — |
| ~~Inverse ORB population reproduction~~ — re-baselined 2026-09-07 on the 63 journal arms; **closed 2026-09-08 by the decision-time replay** (`docs/inverse-orb-decision-time-replay-2026-09-08.md`): the +$1,026.64 / PF 5.28 figure used a fill one 5m bar late and held 37 fills beyond their own stop; corrected result 22 admissible fills, +$29.44, PF 1.14, H2 negative. Sample was never the binding constraint. Verdict → BROKEN | — | — |
| **Forward review checkpoint (set 2026-09-07)** — inverse ORB forward-paper lane and the transition failed-breakdown shadow detector are in *collect* mode: no re-study, re-baseline or new backtest before the checkpoint. Review at the **earlier of 2026-12-07 or 100 IOC-filled inverse ORB arms** (the 100+ preferred sample; canonical set is 63). Report then: inverse ORB fills/armed since 2026-09-07, net, PF, H1/H2 by fill date, session split, top-3-month share, reported as admissible vs `ENTRY_BRACKET_INVALID_AT_FILL` separately under the decision-time contract (`docs/inverse-orb-decision-time-replay-2026-09-08.md`); shadow-detector firings by regime and instrument. The wide-stop lane has its own checkpoint in its spec. **Amended 2026-09-08:** the 63-arm +$1,026.64 / PF 5.28 baseline is RETIRED and must not be used as a comparison target; the lane's standing is BROKEN, so the checkpoint is a report on whether anything admissible was collected, not a promotion review. **Amended 2026-09-24:** the inverse ORB lane is **not in collect mode** — it has been NOT ACTIVE since #517 (2026-09-08) and has zero current valid forward evidence; the inverse half of this checkpoint has nothing to report and is closed. The transition shadow-detector half is unaffected | Inverse ORB promotion (sample); transition reclaim shadow n | Claude Code (report only), operator (decide) |
| ~~3-2-2 First Live trigger-timing parity audit~~ — **done 2026-09-18** (`docs/322-trigger-timing-ab-2026-09-18.md`): exact 34-candidate parity; completed close >32 ticks adversely detached on 13/34; pre-armed First Live +$2,709.66 at 3 ticks with both halves positive. Timing edge survives; sample/risk blockers remain. | — | — |
| 3-2-2 prospective First Live evidence — **superseded by OVERFIT (2026-11-11, AFS-0677/AFS-0678).** Timing parity was resolved offline, but the preregistered older-slice test failed, so this item no longer gates a promotion path. Observation-only 1m observer and the `wide_stop_6k` shadow lane keep collecting until the next authorized release, then may be switched off there (AFS-0678). They feed no decision, and any variant needs a new preregistered trial. Whether they are running on the box is UNVERIFIED. | none — closed in its current form | shadow collection only; no decision use |
| ~~**MNQ sustained trend continuation v1 retrospective screen**~~ — **CLOSED 2026-09-22 / WAIT**. Frozen head `cd50f423c77a87255f3b1b19160bb9566f902011`; causal coverage 23,533/23,533 bars. 36 fills, 34 terminal, +$576.18 net, PF 1.762, H1 +$410.54, H2 +$165.64, max DD $172.42. It failed two preregistered gates: >=40 terminal fills and PF >=1.94. No tuning, rerun, session rescue, stop/target change, runner, SHORT mirror, paper/DEMO activation, or runtime integration is authorized. PR #912 preserves the unmerged research/closure record. | retrospective sample / PF | closed; new materially different idea requires new preregistration |
| ~~**Daily 2-2 trigger-timing / entry-identity audit**~~ — **DONE 2026-09-18** (`docs/daily22-trigger-timing-ab-2026-09-18.md`). Activation baseline reproduced exactly: 34 fills, +$13,885.18, PF 2.0171, max DD 25.1528%. Current CME-day completed-close variant: 34 fills, +$13,571.68, PF 1.9482, both halves positive. All 34 fills required a trigger-bar close 2–202 ticks favorable to the planned breakout entry (median 33). Preregistered true-touch variant: **0 admissible fills at 1/2/3 adverse entry ticks** because fixed planned 2R + actual-fill R:R >=2 is mechanically incompatible with adverse touch slippage. Keep completed-close and first-touch as separate strategy identities; any target/R:R/fill redesign requires a new preregistration. | rule identity / entry architecture | operator decision; no runtime change |
| ~~**Miyagi completed-hour timing audit**~~ — **DONE by #776**, but **follow-up causal audit 2026-09-19 found a second replay defect** (`docs/futures-causal-mechanics-audit-2026-09-19.md`): the trigger-touch 5m bar is excluded from immediate stop/T1 resolution. Frozen MNQ 2024-09-18 flips WIN→LOSS; 2-tick MNQ becomes +$425.33 / PF 2.322. Research replay correction/regeneration is **complete repo-side**; runtime remains parked. See `docs/miyagi-trigger-bar-replay-fix-2026-09-19.md`. | — | fixed; no deploy |
| ~~4HR completed-1H stop timing audit~~ — **done 2026-09-18** as part of the pre-armed-touch study. Two hour-boundary MNQ candidates changed stop reference when the stop was restricted to the last 1H candle genuinely complete before the trigger bar, proving the old later-close timestamp could leak a newly-completed 1H bar. | — | — |
| VWAP rejection Pine deployment sequencing (send `vwap_failed_reclaim`; fix stale `signal_strategy` branch at `.pine:443`) | VWAP rejection live eligibility | Operator decision (flagged in PR #321, still open) |
| ~~VWAP reclaim per-strategy walk-forward split~~ — **done 2026-07-26**, isolated honest-fill run (not the old market-fill journals — see profile above for why): WAIT confirmed on 3 independent grounds (H2 negative, MNQ n=21 thin, fails 3-tick slippage); see `vwap-reclaim-canonical-evidence-2026-07-26.md` | — | — |
| Runner exit promotion — **ORB breakout resolved 2026-07-26: runner tested directly under honest fills (isolated, both exit modes), found WORSE than static (PF 0.381 vs 0.463), not a blocker that was gating a real edge. VWAP hold's exit-mode question remains separately open.** | VWAP hold lane only now | Operator decision (VWAP hold) |

---

## Build Queue (in order)

1. ~~4HR Re-Trigger detector~~ — done (canonical state machine, #317;
   research detector `research/detector_4hr_retrigger.py`)
2. ~~12HR Miyagi detector~~ — detector done (2026-07-26, see
   `12HR_MIYAGI_CANONICAL_EVIDENCE_2026-07-26.md`). Evidence verdict is
   **WAIT** (Operator ruling AFS-0063). It stays a research detector, not
   executable or promotable under current account and runtime constraints.
   Nothing is activated.
3. ~~60M 3-2-2 detector~~ — done, PR #340 (2026-07-26)
4. **Reconcile each detector against manual samples** — before any backtest
5. ~~Initial IOC replay for all three~~ — done 2026-09-07 (#483). **Timing follow-up:** 4HR and 3-2-2 documented touch/First-Live rules were not faithfully represented by waiting for completed 5m closes and now have causal pre-armed offline A/Bs. Miyagi's completed-hour lookahead was fixed by #776, and the 2026-09-19 causal/mechanics audit then found a separate trigger-bar replay defect: immediate stop/T1 is suppressed on the entry bar. That research replay was corrected and regenerated for the trigger-bar defect; the 2026-09-19 JSON remains the last replay committed in this repo. The evidence verdict is **WAIT** (Operator ruling AFS-0063). Miyagi stays a research detector, not executable or promotable under current account and runtime constraints. Current account stop/R:R blockers remain unchanged. Nothing is activated.
6. ~~Runner exit promotion~~ — **ORB breakout: resolved 2026-07-26**, runner
   tested directly (isolated, honest fills, both exit modes on identical
   candidates) and found worse than static, not a gate that was hiding a
   real edge — strategy is WAIT on its own honest merits, not on runner's
   status. VWAP hold's own exit-mode question remains open separately.
7. ~~VWAP hold isolated fill test~~ — done, PR #307 + evidence-package
   addendum (2026-07-23); open item is now the IOC open-vs-close reference
   price decision (operator), not a test to run
8. ~~VWAP hold entry definition~~ — done, fully specified at
   `strategy/signal_engine.py:2074-2134`; see
   `VWAP_FAMILY_SOURCE_OF_TRUTH_AUDIT_2026-07-26.md`
9. **FVG parameter definition** — after above queue clears
10. ~~**Hypothetical-ledger forward paper lane for the wide-stop family (B+)**~~ —
    **BUILT / DEPLOYED / ACTIVE EVIDENCE COLLECTION** (#510 and later safety/
    deployment fixes). The isolated wide-stop paper ledgers run under
    `WIDE_STOP_LEDGER_MODE=paper_sim`; the guarded Tradovate route is DEMO-only
    with matching proof pins; no promotion path exists. The current handoff is
    authority for the active $4k 4HR / $5k 3-2-2 evidence contracts and shared
    epoch constraints. Do not rebuild or reset this lane merely because this
    historical Build Queue once said "not started."

---

## Pipeline Gates (nothing skips these)

Every strategy must pass in order:
1. Rules complete and reproducible
2. Detector built
3. Detector reconciled against manual samples
4. Honest fill replay (IOC-faithful or realistic)
5. Walk-forward both halves positive
6. Slippage test survives 3-tick adverse
7. Adequate sample (minimum 30 per cell, prefer 100+)
8. Drawdown within acceptable limits

**Only after all 8 gates: eligible for paper proof.**
**Only after paper proof accumulates sufficient live evidence: eligible for live consideration.**

---

## What Does Not Authorize Execution

- A positive target touch rate alone
- A positive result under always-fills (market entry legacy model)
- A positive result under plan-price fills for a close-confirmed level
  predicate — 2026-09-07 audit: this assumption alone was worth +$20.7k
  (ORB Reclaim MNQ), +$23.0k (ORB Breakout), +$102.9k (VWAP Hold) of
  historical P&L that a resting order at the same level never earns
- A positive result in one walk-forward half only
- A positive result in one session only without session restriction in the rules
- Rules doc completion
- A promising manual study without a coded detector
