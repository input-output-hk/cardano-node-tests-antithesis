# Governance test properties


Every assertion the `gov-cli` drivers emit, so "what's actually tested" is
answerable by reading this file instead of grepping
`components/gov-cli/composer/governance-python/`.

Antithesis groups these the same way in a report's **Properties** panel:

- **Always** — must hold every time it's checked. A single failure is a
  real bug.
- **Sometimes** — must be true at least once across the whole run. Never
  being true is a coverage failure; individual false samples are expected under faults.
- **Reachable** / **Unreachable** — the driver got here at least once /
  must never get here. An `unreachable` id firing IS a failure.

Every driver also emits `<name>_exits_zero` (Always) and `<name>_aborted`
(Unreachable) via the shared `helper_sdk.run_driver` wrapper — omitted
below since they're identical scaffolding, not test-specific behavior.
`first_setup.py` doesn't emit `setup_exits_zero` (a pre-existing gap,
kept as-is — see the driver-simplification commit). The Leios endorser
probe suppresses all its SDK properties, including scaffolding, in Conway.

**Reading a red Leios report:** in Leios mode the `tx-firehose` service
puts sustained transaction load on `relay1`, which every driver queries.
That gives `chain_progress_relay_unreachable` and the various
`*_node_not_ready` assertions a load-related failure mode they don't have
in Conway — a saturated mempool during a stall is when a
`LocalStateQuery` is most likely to time out. Check whether the load was
running before reading one of those as a node bug; `TX_FIREHOSE=false`
re-runs without it.

## `first_setup.py` — one-shot setup, no fault injection

| Assertion | Type | Meaning |
|---|---|---|
| `special_dreps_setup entered` | Reachable | special-DRep setup phase ran |
| `special_dreps_setup_already_done` | Sometimes | special-DRep setup was a no-op (idempotent restart) |
| `special_dreps_registration_failed` | Unreachable | special-DRep registration tx failed |
| `special_dreps_registration_submitted` | Sometimes | special-DRep registration tx submitted |
| `special_drep_<name>_confirmed` | Sometimes | a special DRep's delegation landed as expected |
| `special_dreps_setup_complete` | Sometimes | special-DRep phase finished |
| `first_setup entered` | Reachable | setup driver ran |
| `governance_setup_already_done` | Sometimes | setup was a no-op (idempotent restart) |
| `setup_node_not_ready` | Unreachable | node never answered within the wait budget |
| `setup_registration_failed` | Unreachable | main CC/DRep registration tx failed |
| `governance_registration_submitted` | Sometimes | main registration tx submitted |
| `committee_active_after_setup` | Sometimes | ≥1 CC member active right after setup |
| `dreps_registered_after_setup` | Sometimes | ≥1 DRep registered right after setup |
| `payment_pool_funded` | Sometimes | setup observed the configured lovelace output at every payment address |
| `payment_pool_funding_failed` | Unreachable | setup could not verify the full pool. Details include the last observed funded count, expected count, signed transaction availability and last exception if any. Retries reuse the saved signed transaction. |
| `governance_setup_complete` | Sometimes | setup finished end to end |
| `leios_pool_keys_seeded` | Sometimes, Leios only | every genesis-registered producer's voting key matches its staged BLS verification key before governance setup; p1 is excluded only in the opt-in rotation run |
| `leios_pool_keys_active` | Sometimes, Leios only | every producer's active ledger voting key matches its staged BLS verification key after setup; in the rotation run this includes p1's on-chain registration |
| `leios_pool_keys_setup_failed` | Unreachable, Leios only | genesis voting-key verification failed; setup returns 1 without enabling faults |

Leios bootstrap seeds the producer BLS keys and their proofs of possession in
genesis before consensus constructs the initial stake snapshots. The configurator
uses the same pinned Leios CLI as gov-cli to generate registration certificates,
then extracts their key/proof pairs after checking the producer key and pool ID.
Only the voting-key fields change; pledge, cost, margin, owners, VRF, reward
account, stake delegation and funds remain intact. Both the pinned `leiosKey`
and newer `blsKey` JSON spellings carry the same key/proof pair. Setup verifies
active keys and fails rather than falling back to a delayed pool update.
This replaces `leios_pool_keys_submitted`; there is no pool-update transaction
or extra setup epoch wait. Conway does not seed or check these keys.

## `parallel_driver_create_action.py` — submit one InfoAction

| Assertion | Type | Meaning |
|---|---|---|
| `create_action entered` | Reachable | driver ran |
| `create_action_node_not_ready` | Unreachable | node never answered within the wait budget |
| `info_action_created` | Sometimes (True and False variants) | coverage of both submit outcomes |
| `gov_op_under_perturbation` (`op: create`) | Sometimes | an InfoAction landed while the chain was recently stalled |

## `parallel_driver_vote.py` — batch missing DRep/SPO/CC votes

Missing credentials are batched onto one expiring InfoAction, with an
independent random YES/NO/ABSTAIN decision per voter. Completed actions yield
to the next incomplete action; replacements continue once all are complete.
A workload-local nonblocking lock prevents overlapping batches. Participation
is observed before submission as well as after, so a failed submit cannot hide
an already reached threshold. The majority is a count of recorded votes of any
decision, not a stake-weighted approval threshold. Coverage is seeded false
once setup completes.

The voter does not depend on the separate creator being scheduled first.
After a successful query finds no votable InfoAction, it creates one using
the payment address it already holds, re-queries the ledger, and casts the
same missing-credential batch. Expired proposals are excluded using the
current epoch. Missing or unavailable queries remain unknown: they cannot
trigger creation or count as an empty/live queue.

On Leios, CLI calls have a 20-second process-group deadline and transaction
inclusion is polled at most twelve times, five seconds apart, instead of
waiting for new blocks under faults. These bounds apply only to these voting
steps; Conway retains its existing clusterlib submission path. Inclusion of a
transaction alone never supplies live-action or recorded-vote evidence.

| Assertion | Type | Meaning |
|---|---|---|
| `vote entered` | Reachable | driver ran |
| `vote_node_not_ready` | Unreachable | node never answered within the wait budget |
| `actions_live` | Sometimes | ≥1 votable action existed in gov-state |
| `vote_transient_failure` | Sometimes | a vote submit failed transiently (retried next tick) |
| `info_action_vote_unavailable` | Sometimes, optional | preparation or a strict InfoAction query was interrupted; no live-action or vote evidence is invented |
| `vote_submitted` | Reachable | a vote was actually submitted |
| `vote_recorded_<kind>` | Sometimes | the submitted credential's exact decision was recorded for that voter kind |
| `vote_decision_<yes\|no\|abstain>` | Sometimes | that decision was cast at least once |
| `vote_decision_<decision>_by_<kind>` | Sometimes | that decision/voter-kind combination occurred |
| `action_voted_by_all_roles` | Sometimes | a single action got votes from all 3 roles |
| `action_majority_reached` | Sometimes | a single action has at least ceil((NUM_DREPS + NUM_POOLS + NUM_CC)/2) recorded votes of any decision |
| `gov_op_under_perturbation` (`op: vote`) | Sometimes | a vote landed while the chain was recently stalled |

## `parallel_driver_create_treasury_withdrawal.py` — submit one TreasuryWithdrawals action

Unlike an InfoAction, this DOES ratify and enact once DRep+CC approval
clears (SPOs can't vote on it at all - see the vote driver below), so it
exercises the enactment/treasury-debit path the InfoAction workload
deliberately skips. `transfer_amt` is kept small (1-5 ADA) so a long run
can't meaningfully drain the treasury even with many enactments.

Receiver 1 is reserved for guided payout, and receiver 2 for an unvoted
proposal that expires. Both are prioritised before the remaining random
receivers. Creators and voters share a nonblocking submission lock; the
observer has its own lock and continues during blocked submissions. Each
receiver has a separate nonblocking lock for preparing and updating its claim.
The creator
journals the signed transaction's id before broadcasting and bounds its
validity to one epoch, so an interrupted submission remains attributable and
cannot arrive after its claim is reclaimed. It releases the receiver lock after
journalling, before broadcasting or waiting for confirmation. Before that
point, only the receiver being prepared is excluded from observation. A killed
creator releases its kernel lock, allowing stale-claim reclamation.
Journal updates are atomic; the observer rereads each claim under its receiver
lock before applying observations, so a reused receiver cannot inherit stale
attribution.

| Assertion | Type | Meaning |
|---|---|---|
| `create_treasury_withdrawal entered` | Reachable | driver ran |
| `create_treasury_withdrawal_node_not_ready` | Unreachable | node never answered within the wait budget |
| `treasury_withdrawal_created` | Sometimes (True and False variants) | coverage of both submit outcomes |
| `treasury_withdrawal_query_unavailable` | Sometimes | a treasury query failed, returned an unusable schema, or could not acquire a consistent snapshot; claims remain pending |
| `gov_op_under_perturbation` (`op: create_treasury_withdrawal`) | Sometimes | a treasury withdrawal action landed while the chain was recently stalled |

## `parallel_driver_vote_treasury_withdrawal.py` — guided approval and random DRep/CC votes

Restricted to DRep and CC voters — cardano-node-tests' own
`test_enact_treasury_withdrawals` confirms the CLI rejects an SPO vote on
this action type with a `StakePoolVoter` error, so SPOs are left out of
the roster rather than submitted and expected to fail.

The guided proposal gets all missing YES votes in one transaction, using the
recorded vote for each specific credential. Its votes are never overwritten by
the random lane. Receiver 2 never receives votes from this driver, keeping
expiry independent of the payout path. Other proposals retain YES/NO/ABSTAIN
selection, concentrated on at most three expiring actions and preferentially choosing an unrecorded
voter. All live proposals are checked for participation, independently of a
new submission succeeding. Headcounts are coverage, not governance approval:
actual stake-weighted DRep and committee thresholds are checked by the ledger,
whose ratification result is observed below.

| Assertion | Type | Meaning |
|---|---|---|
| `vote_treasury_withdrawal entered` | Reachable | driver ran |
| `treasury_withdrawal_actions_live` | Sometimes | ≥1 votable treasury withdrawal action existed in gov-state |
| `treasury_withdrawal_vote_transient_failure` | Sometimes | a vote submit failed transiently (retried next tick) |
| `treasury_withdrawal_vote_submitted` | Reachable | a vote was actually submitted |
| `treasury_withdrawal_vote_recorded_<kind>` | Sometimes | the specific submitted credential's decision was recorded |
| `treasury_withdrawal_vote_decision_<yes\|no\|abstain>` | Sometimes | that decision was cast at least once |
| `treasury_withdrawal_vote_decision_<decision>_by_<kind>` | Sometimes | that decision/voter-kind combination occurred |
| `treasury_withdrawal_voted_by_drep_and_cc` | Sometimes | a single action got votes from both roles |
| `treasury_withdrawal_majority_reached` | Sometimes | a single action has at least ceil((NUM_DREPS + NUM_CC)/2) recorded votes of any decision; participation only, not ratification |
| `treasury_withdrawal_guided_votes_recorded` | Sometimes | all available guided DRep/CC credentials have recorded YES votes |
| `gov_op_under_perturbation` (`op: vote_treasury_withdrawal`) | Sometimes | a vote landed while the chain was recently stalled |

## `anytime_treasury_withdrawal_enactment.py` — runs continuously, including under faults

Before submitting an action, the creator reads its free recipient's balance at
the immutable tip under the receiver lock. The two bracketing immutable tips
must stay in the same epoch and move monotonically; ordinary block advancement
is allowed. These isolated reward credentials are never used for withdrawals,
delegation or deposit returns, and a receiver with a pending action cannot be
claimed. Missing accounts or malformed balances remain unknown. This initial
single-account baseline does not need a governance snapshot.

Pairs with the creator above. Governance and recipient balance are read at
the immutable tip, with matching tip hashes before and after the queries.
An unavailable query, unregistered recipient or advancing snapshot is unknown,
not an empty proposal set or zero balance. A claim is resolved only when its
action is absent from both volatile and immutable governance and the immutable
slot has passed its submission validity bound. Claims abandoned before the
pre-broadcast journal are reclaimable after two immutable epochs.

`nextRatifyState.enactedGovActions` supplies the ratification witness. Once
that immutable approval is followed by a terminal action in a later epoch,
the recipient must have received exactly the requested amount. A terminal
action without observed ratification may have expired or never been included.
Expiry coverage requires an earlier immutable inclusion witness and its ledger
`expiresAfter` epoch, followed by immutable disappearance beyond that epoch and
an unchanged recipient balance. Never-included submissions do not count.
The payout recipient and successfully expired receiver 2 remain reserved and
are checked throughout the run for delayed or duplicate payments.

On Leios, the anytime observer can confirm the guided payout even if the
recovery command never runs. If the immutable tip is within the setup margin
of the next epoch after ratification, the observer releases both locks and
waits once (at most 600 virtual seconds with the current genesis). It then
reacquires the locks, checks the action ID and repeats the same ledger checks
with fresh snapshots. A stalled tip or unavailable query leaves the payout
unconfirmed. Conway keeps its single observation per invocation.

Expiry is observational (`must_hit=False`): at production k=150 each epoch
lasts 50 minutes, and a proposal created after setup may remain live until
epoch 5, beyond the three-hour moog budget. It stays visible when unexercised;
immutable expiry evidence and the Always zero-payout check are still required
whenever the outcome occurs. The isolated expiry lane does not shorten the
shared governance lifetime or change production timing.

The majority, guided-YES, ratification and payout Sometimes properties are
emitted false before their success paths, so an unexercised phase stays visible
and fails coverage. The treasury workload applies to both Conway and Dijkstra;
it does not change the Leios-only gates of the load and EB probes.

Before the existing delegation epoch wait, setup funds a dedicated payment
credential, donates enough treasury funds for one maximum withdrawal per
recipient, and submits the guided withdrawal with confirmed YES votes from all
DReps and committee members. Genesis starts with an empty treasury; the donation
becomes available at the first epoch boundary, allowing ratification without
waiting for natural reward funding. Fault exploration starts with the approved
proposal pending settlement. Parallel lanes still exercise submission under
faults. Ratification, exact payout and overpayment checks remain mandatory.
Setup saves the exact signed proposal before journalling its action id and
rebroadcasts that same transaction if submission was interrupted. Failed
preparation prevents setup from completing. Protocol parameters and production
epoch timing are unchanged.

Treasury snapshot assertions include the receiver and action id, immutable slot
and epoch, observed ratification epoch, submission validity bound, both proposal
presence flags, and `waiting_reason`. The reason identifies a proposal still
live at the immutable or volatile tip, a validity bound not yet immutable, or a
wait for the next immutable epoch. It is null when terminal accounting is
eligible. Ratification observations carry the same details. These diagnostics
do not add queries or change the accounting predicates or coverage requirements.

| Assertion | Type | Meaning |
|---|---|---|
| `treasury_withdrawal_setup_ready` | Sometimes | setup confirmed the isolated guided proposal and every expected DRep/CC YES vote before its epoch wait |
| `treasury_withdrawal_setup_failed` | **AlwaysOrUnreachable** | guided payout preparation exhausted retries or failed; setup cannot complete |
| `treasury_withdrawal_enactment entered` | Reachable | checker ran |
| `treasury_withdrawal_query_unavailable` | Sometimes | retryable query/snapshot failure; no claim is resolved from unavailable state |
| `treasury_withdrawal_query_progress` | Sometimes, optional; Leios observers only | query name, immutable/volatile target, start/finish phase and remaining query budget; diagnostic only |
| `treasury_withdrawal_slot_reclaimed_after_abandonment` | Sometimes | a funds-receiving claim outlived a create-driver process that died mid-submit, and was self-healed |
| `treasury_withdrawal_ratified` | Sometimes | the ledger reports a tracked treasury action ratified at the immutable tip |
| `treasury_withdrawal_enacted_correctly` | Sometimes | an immutable, terminal withdrawal's recipient balance increased by exactly the transferred amount. The stage and waiting reason distinguish initial coverage registration (`awaiting_snapshot`) from a pending guided payout. |
| `treasury_withdrawal_resolved_without_payout` | Sometimes (`must_hit=False`) | a withdrawal previously observed at the immutable tip expired and left both live and immutable sets with zero recipient balance delta |
| `treasury_withdrawal_no_overpay` | **Always** | a pending or retained guided claim's immutable balance delta is between zero and its transfer amount |
| `treasury_withdrawal_expired_no_payout` | **Always** | the isolated unvoted receiver remains unpaid after witnessed expiry, including on later checks |
| `treasury_withdrawal_payout_matches_ratification` | **Always** | a terminal action with immutable ratification evidence paid exactly its transfer amount in a later epoch |

## `eventually_treasury_withdrawal.py` — treasury settlement after fault recovery

Applies to both Conway and Leios. Antithesis stops scheduling `anytime_`
commands while terminal `eventually_` or `finally_` commands run, so the
continuous observer alone cannot witness a later epoch during recovery.
This dedicated recovery command polls the already-prepared guided recipient
through ratification and settlement, using the same immutable accounting checks
as the continuous observer. It submits no transactions or votes and does not
depend on another workload's recovery command running first.

The existing mandatory ratification and payout Sometimes assertions remain
enabled. A successful recovery requires an exact terminal payout; missing
claims, unavailable queries and stalled slots cannot count as success. Retry
sleep is bounded using a loop counter; exhaustion fails an Always assertion.
Conway retains its three-epoch budget and existing setup timing. In Leios,
setup observes the guided action's immutable ratification and waits until its
immutable settlement boundary is at most 1.5 genesis-derived confirmation
windows away before releasing faults (2,250 slots or 450 seconds at production
k). The live chain typically leads the immutable tip by one window, leaving
roughly 150 seconds for faults before the live epoch changes. Setup shortens
its last polling delay to target that window. If optional setup already
crossed settlement, setup requires a fresh exact immutable payout read.
The terminal Leios budget is
four confirmation windows of settlement wait (20 minutes at production k), plus
a separate query allowance of the same size. This keeps enactment reachable
within a bounded terminal branch without changing k, epoch length, votes, or
accounting checks.
Quiet recovery backs off between epoch observations after ratification. Leios
normally polls every quarter of its settlement window, including after query
failures. A ratified withdrawal allows one earlier poll at the estimated
immutable epoch boundary. The remaining polls share the remaining time, keeping
the same five attempts and full settlement wait. Production k and epoch timing
are unchanged.
Leios continuous and terminal observers use finite CLI queries (at most five
seconds, then a two-second kill grace, with a further process guard). They make
one CLI attempt per query; retrying belongs to the observation loop. The source
cluster used for submissions and Conway's CLI path are unchanged.

Leios recovery reserves the maximum possible query duration **before each
query**, including its process guards. Query work and settlement sleeps each
have a finite four-window allowance: at most 40 minutes combined at production
k. Successful queries cannot spend the wait needed for immutable settlement.
Fast queries do not earn their reservation back. The shorter
deadline for accelerated local genesis windows leaves room for repeated
snapshots. An exhausted query budget is unavailable evidence, never a zero
balance or a resolved claim. This bounds failed-query overhead that a sleep-only
counter misses. Exact-payout, ratification, overpayment and command-exit
assertions retain their existing requirements.
Other terminal commands may be selected on other timelines; this command is a
separate treasury recovery path, not a guarantee that every timeline settles.

| Assertion | Type | Meaning |
|---|---|---|
| `treasury_withdrawal_recovery entered` | Reachable | treasury recovery command ran |
| `treasury_withdrawal_recovered` | **Always** | the guided withdrawal settled for exactly its requested amount within the recovery budget |
| `treasury_withdrawal_recovery_aborted` | **AlwaysOrUnreachable** | an unexpected exception escaped the recovery logic |
| `treasury_withdrawal_recovery_exits_zero` | **Always** | recovery command returned zero; failures are assertions |
| `leios_treasury_recovery_ready` | Sometimes, Leios only | setup freshly observed exact settlement or immutable ratification within the prepared settlement window |
| `leios_treasury_recovery_setup_failed` | Unreachable, Leios only | setup could not position or verify the guided action within two epoch durations; faults must not be released |

## `parallel_driver_create_pparam_update.py` — submit one ParameterChange action

Unlike the other two action types, this one is *chained*: the ledger
tracks one "current" ParameterChange lineage at a time, and every new
proposal must reference the previous one's txid/index
(`helper_gov.get_prev_pparam_action`, queried live off gov-state each
tick) or the ledger rejects it outright. This DOES ratify and enact once
DRep+CC approval clears, exercising the enactment path for a real
protocol-parameter change. SPOs are not in the roster: their eligibility
depends on whether the targeted parameters fall in Conway's
security-relevant group, and the allowlist below stays out of it, so an
SPO vote here is rejected outright (see the vote driver). Only ever
targets a small allowlist of parameters
(`helper_gov.PPARAM_ALLOWLIST`) confirmed safe to toggle repeatedly -
neither affects fee/size math other drivers rely on, nor anything this
testnet's own genesis/config hardcodes.

| Assertion | Type | Meaning |
|---|---|---|
| `create_pparam_update entered` | Reachable | driver ran |
| `create_pparam_update_node_not_ready` | Unreachable | node never answered within the wait budget |
| `pparam_update_created` | Sometimes (True and False variants) | coverage of both submit outcomes |
| `gov_op_under_perturbation` (`op: create_pparam_update`) | Sometimes | a pparam update action landed while the chain was recently stalled |

## `parallel_driver_vote_pparam_update.py` — batch missing DRep/CC votes

Restricted to DRep and CC voters, same as
`parallel_driver_vote_treasury_withdrawal.py` — but for a different
reason. SPO voting eligibility on a ParameterChange action depends on
whether the targeted parameters fall in Conway's security-relevant
group; a real ledger rejection (`ConwayGovFailure (DisallowedVoters
(StakePoolVoter ...))`) confirmed this driver's SPO votes were
unconditionally rejected, since `helper_gov.PPARAM_ALLOWLIST`
deliberately targets only non-security-group parameters. SPOs are left
out of the roster rather than submitted and expected to fail every
time.

One transaction fills missing voter credentials on the earliest-expiring
votable proposal, with an independent random YES/NO/ABSTAIN choice per voter.
Completed proposals yield to incomplete ones before existing votes are replaced.
Expired actions still awaiting ledger removal are excluded from submission.
A workload-local nonblocking lock serializes vote batches; neither creators
nor observers acquire it. Participation is checked before and after submission,
and the majority coverage goal is registered false after setup even if no vote
can be submitted. A query failure remains unknown and is retried later.

On Leios, a successfully queried empty votable set is supplied by the same
invocation using the existing ParameterChange creator's allowlist and lineage
query. The voter returns after creating the proposal. The next parallel or
recovery invocation queries the ledger again before voting. This limits each
invocation to one transaction. Leios checks for inclusion after one second
and then resumes the normal five-second schedule with the same overall sleep
budget. Conway retains its existing separate creator and submission paths.

| Assertion | Type | Meaning |
|---|---|---|
| `vote_pparam_update entered` | Reachable | driver ran |
| `vote_pparam_update_node_not_ready` | Unreachable | node never answered within the wait budget |
| `pparam_update_actions_live` | Sometimes | ≥1 votable pparam update action existed in gov-state |
| `pparam_update_vote_transient_failure` | Sometimes | a vote submit failed transiently (retried next tick) |
| `pparam_update_vote_submitted` | Reachable | a vote was actually submitted |
| `pparam_update_vote_recorded_<kind>` | Sometimes | the specific submitted DRep/CC credential has the requested decision recorded |
| `pparam_update_vote_query_unavailable` | Sometimes | a governance/epoch query failed; no recorded vote or empty ledger state is invented |
| `pparam_update_vote_supply_unavailable` | Sometimes, optional | Leios proposal preparation or submission was interrupted; retry later without inventing evidence |
| `pparam_update_vote_decision_<yes\|no\|abstain>` | Sometimes | that decision was cast at least once |
| `pparam_update_vote_decision_<decision>_by_<kind>` | Sometimes | that decision/voter-kind combination occurred |
| `pparam_update_voted_by_drep_and_cc` | Sometimes | a single action got votes from both roles |
| `pparam_update_majority_reached` | Sometimes | a single action has at least ceil((NUM_DREPS + NUM_CC)/2) recorded votes of any decision; participation, not ratification |
| `gov_op_under_perturbation` (`op: vote_pparam_update`) | Sometimes | a vote landed while the chain was recently stalled |

## `eventually_leios_info_voting.py` and `eventually_leios_pparam_voting.py`

Independent Leios-only post-fault retries for the two ordinary voting
workloads. Each invokes only its own voter and can supply its own proposal;
neither requires the other workload or a separately scheduled creator.
No new funds, credentials, locks, or shared journal are introduced: each
retains its existing workload lock and payment-source lock, and live
gov-state remains the proposal queue. Recovery reserves four genesis-derived
confirmation windows of polling, with at least 24 polls for accelerated local
networks. Each operation also has the finite CLI/submission bounds above.
The slot deadline includes submission time, and four consecutive steps
without tip progress (or with unavailable queries) stop retries even when
the chain cannot advance. Outer polling counts alone are not the deadline.

Recovery stops only after a fresh query shows a votable proposal with a
recorded majority **and** every eligible role represented, on the same
proposal. The original `actions_live`, `action_majority_reached`,
`action_voted_by_all_roles`, and corresponding `pparam_update_*` properties
remain mandatory and are observed by these retries as well as by parallel
drivers. Exhausting retries does not satisfy them. These commands perform no
workload operations or ledger queries on Conway.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_info_voting_recovery entered` / `leios_pparam_voting_recovery entered` | Reachable | command ran |
| `leios_info_voting_recovery_unavailable` / `leios_pparam_voting_recovery_unavailable` | Sometimes, optional | this workload's retry was interrupted or could not query the ledger |
| `leios_info_voting_recovery_aborted` / `leios_pparam_voting_recovery_aborted` | Unreachable | unexpected command failure |
| `leios_info_voting_recovery_exits_zero` / `leios_pparam_voting_recovery_exits_zero` | Always | command returns zero |

## `anytime_pparam_update_enactment.py` — runs continuously, including under faults

Pairs with the create driver above: confirms whether each tracked
ParameterChange action, once it leaves the live set, actually changed
the targeted protocol parameter. Unlike a treasury withdrawal, there's
no overpay-style bug class here - setting a protocol parameter is
idempotent (re-enacting the same value twice is harmless, unlike
crediting a balance twice), so this driver only records which outcome
happened, with no Always invariant.

| Assertion | Type | Meaning |
|---|---|---|
| `pparam_update_enactment entered` | Reachable | checker ran |
| `pparam_update_enactment_unavailable` | Unreachable | node didn't answer a gov-state query (absorbed, not flagged) |
| `pparam_update_enacted_correctly` | Sometimes | a resolved action's targeted parameter matched the expected value |
| `pparam_update_resolved_without_enactment` | Sometimes | an action left the live set (rejected/expired) without the parameter changing |

## `anytime_govstate_invariant.py` — runs continuously, including under faults

| Assertion | Type | Meaning |
|---|---|---|
| `govstate_invariant entered` | Reachable | invariant check ran |
| `govstate_unavailable` | Unreachable | node didn't answer a gov-state query (absorbed, not flagged) |
| `govstate_well_formed` | **Always** | gov-state always parses and exposes a `proposals` array |
| `committee_quorum_maintained` | **Always** | authorized CC members never drop below `committeeMinSize` (2), even under fault injection |
| `special_drep_<name>_delegation_stable` | **Always** | the always-abstain/always-no-confidence delegations never drift once on-chain |
| `action_near_expiry` | Sometimes (not required) | an action reached its final epoch before expiry (lifecycle coverage) - see note below |

## `anytime_chain_progress.py` — the perturbation witness, runs continuously

Leios checks for progress after five seconds and can finish as soon as the
relay tip advances. A flat or lower tip still requires a final sample after
the full configured window (20 seconds by default). Conway keeps its two
samples over the full window. An unavailable tip never counts as a stall.

| Assertion | Type | Meaning |
|---|---|---|
| `chain_progress entered` | Reachable | probe ran |
| `chain_progress_relay_unreachable` | Unreachable | relay1 (fault-excluded) didn't answer — should be rare |
| `chain_stalled_under_fault` | Sometimes | faults actually halted block production at least once (proves perturbation is real) |
| `chain_producing` | Sometimes | the chain produced blocks during a sample window |
| `relay_reachable_under_fault` | **Always** | relay1 must always answer, since it's excluded from faults |

## `anytime_leios_load.py` — Leios load witness, runs continuously

Leios-only: in Conway the load generator is inert by design, so this
driver asserts nothing at all there rather than leaving an unfired
Sometimes as noise. It gates on `protocolVersion.major` in the generated
genesis — the same artifact the generator's entrypoint gates on, so they cannot
disagree about whether load is expected.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_load entered` | Reachable | probe ran |
| `leios_load_funding_key_missing` | Unreachable | Leios mode but gov-configurator never staged the funding key — the one case it deliberately only warns about, since failing there would block every service and produce a silently green run |
| `leios_load_observed` | Sometimes | tx-firehose submitted and the chain accepted it — the UTxO set at its funding address changed within a sample window |

`leios_load_observed` is the answer to "did the load actually happen".
Never going green across a Leios run means the generator was dead,
idling or disabled, so nothing in that run says anything about Leios
under fault injection — however green the rest of the report looks.

It is emitted on every sample with the real condition, not only when
true. A Sometimes only has to hold once per run, so the False samples
during a stall cost nothing, and registering it every tick is what makes
a dead generator show up as a never-satisfied must-hit rather than as an
absent property nobody notices.

## `anytime_leios_endorser.py` / `eventually_leios_endorser.py`: endorser-block propagation coverage

Only `leios` and `leios-latest`: the generated genesis protocol major
must be at least 12. Conway emits none of this driver's SDK properties.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_endorser entered` | Reachable | Leios endorser probe ran |
| `leios_nonempty_eb_propagated` | Sometimes, mandatory | A producer forged an EB with `numTxs > 0` and a different configured producer acquired the same EB hash and slot; the paired trace records may be read in separate invocations |
| `leios_endorser_exits_zero` | Always | Leios probe completed normally |
| `leios_endorser_aborted` | Unreachable | Leios probe raised an unexpected exception |
| `leios_endorser_recovery entered` | Reachable | the independent terminal propagation observer ran |
| `leios_endorser_recovery_exits_zero` | Always | the terminal propagation observer returned through the SDK wrapper |
| `leios_endorser_recovery_aborted` | Unreachable | an unexpected exception escaped terminal propagation recovery |
| `leios_endorser_unavailable` | Sometimes, optional | a transient trace/journal read interrupted this invocation, supplying no propagation witness |

This is an Antithesis coverage witness, not a throughput target or a
deadline on fault recovery. A partition can stop propagation for any
individual sample. The property is emitted with False on samples with
no match (including missing traces), so absent evidence cannot silently
remove it from a Leios report. False samples during setup do not count
startup traffic as a successful observation. The first successful post-setup
observer query records a slot watermark; older EBs cannot satisfy the property.

The driver reads the shared tracer volume read-only, matching
`Consensus.LeiosKernel.BlockForged` to `BlockAcquired` across producers.
The private locked journal under `/gov-data/leios_endorser/` retains file
cursors and at most 8192 EB records, joining across scheduler gaps, out-of-order
producer streams, restarts and rotated files. Reads are bounded to 2 MiB per
file and 8 MiB per invocation; backlog is consumed on later calls in round-robin
order rather than discarded by tail sampling. Partial records are retried.
Self-acquisition, mismatched slots, empty EBs, warnings and vote-scheduling
events cannot satisfy it. Both `p1` and `p1.example` hostnames are normalized.
Matching hashes across a fork is still coverage, not evidence of
canonical-chain inclusion or successful certification. The terminal observer
continues independently for four confirmation windows, without relying on an
anytime command or another workload running. A quiet healthy chain can fit the
15 TPS background traffic entirely into ranking blocks. Until a witness is
found, this lane therefore supplies bounded padded payment batches using its
own keys, funds and journal under `leios_endorser/payments/`. The stateless
payment builder is reused; no other workload's accounts, execution order or
completion flag is consulted. Exact signed batches are retained before
broadcast, retried under faults, and retired only after immutable TTL expiry.
The global firehose rate is unchanged. Conway creates no observer state and
emits none of these properties. Submission or private journal entries alone
never satisfy propagation: a real matching cross-producer trace pair is required.

## Isolated certified-EB payments — `parallel_driver_leios_transactions.py` / `anytime_leios_transactions.py` / `eventually_leios_transactions.py`

Enabled only by the v12 genesis used by `leios` and `leios-latest`; all three drivers
emit no SDK properties in Conway, including their wrapper scaffolding. The
Leios workflow selects `tracer-config-leios.yaml`, preserving machine logs and
adding human logs under `/tracer/eb-human`. The pinned node exposes EB
transaction references only in the human format.

The workload owns `/gov-data/leios_transactions`, a dedicated payment source
and recipient, and an `fcntl` lock shared only by its creator and observer.
The source receives a one-time faucet transfer under the existing faucet lock;
subsequent fan-outs and payments use only those private funds. It neither uses
governance payment addresses nor changes pools, committee membership or protocol
parameters. The recipient's outputs are never spent.

Payments are built in batches of up to 16, with about 13 KiB of metadata each,
so a burst can exceed a ranking block's capacity. At most 64 payment records are
pending. Every signed payment is journaled before the first broadcast; uncertain
submissions are retried while valid. Unproven records are retired only after
their validity bound (at most 1500 slots, or one epoch if shorter) is immutable,
allowing fresh attempts without an unbounded journal. After the first complete
witness, submission stops and the retained outputs continue to be checked.

EB references hash the block-format transaction, not its transaction id. For
the current CLI's three-element signed format, the known-valid inclusion flag
is appended while preserving all component bytes. Legacy four-element bytes
are retained unchanged. The
observer reconstructs the complete ordered EB body's CBOR and hashes it,
linking membership to the exact EB hash without guessing from timestamps.
It requires `LeiosCertifiedAndAnnounced`, which carries the actual constructed
header hash with its certificate flag set, rather than the pre-forge
`BlockCertified` trace. The hash-bound announcement in that block's immediate
parent identifies the certified EB. This deliberately witnesses certifying RBs
that also announce a new EB, a subset of all certifications. A hash-linked path
of forged block headers must connect that ranking block to the immutable tip. Missing headers,
orphaned certificates, ordinary-block payments and partial traces cannot satisfy
coverage. UTxOs are queried between two matching immutable tip hashes.

Reads are incremental and bounded to 8 MiB per file per invocation; partial
records are retried after append. Up to 20,000 block headers are retained.
Before this workload's first broadcast, it checkpoints existing logs at their
ends under the journal lock. Setup-era history cannot contain its new payments
and must not consume the bounded reader's recovery budget. Existing journals
retain their cursors and evidence. Negative coverage examples include payment,
EB-membership, certificate and header counts plus unread trace bytes.
Rotated or missing evidence can delay coverage, never establish inclusion.
The checks impose no transaction latency or recovery deadline during faults.

During terminal recovery, Antithesis no longer schedules the normal payment
submitter and anytime observer. The eventual driver continues both operations
with the same funds, lock and journal. Only newly built recovery payments have
their validity capped at 60 seconds. With production timing this frees a full
journal after roughly six minutes instead of ten, including the expected
immutable lag. Existing signed payments, funding and fan-out retain their
original bounds. Genesis already supplies voting keys to
the initial snapshots. Recovery allows four expected immutability intervals,
derived from genesis `k / activeSlotsCoeff * slotLength`, with a minimum of
24 five-second sleeps. At k=150, f=0.1 and slotLength=0.2 this is at most
241 observations and 20 minutes of sleeps plus command execution. It returns
immediately on a complete witness, and still returns if the budget expires.
This gives newly submitted terminal payments and replacement batches time to
become immutable without waiting several production epochs.
Expired or ordinary-ranking-block payments do not satisfy coverage; fresh
recovery payments can provide the witness. Such a witness establishes recovery
of certification, not that a newly submitted payment experienced faults.
The same mandatory certification property and exact-output assertions apply;
exhausting the polling budget does not manufacture successful coverage.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_transactions entered` | Reachable | isolated payment driver ran |
| `leios_tx_tracking entered` | Reachable | certified-EB observer ran |
| `leios_tx_recovery entered` | Reachable | Leios-only post-fault payment submission and observation ran |
| `leios_tx_recovery_summary` | Sometimes (not required) | Last observed state, completion flag and peak counts across recovery attempts. Peaks can come from different batches and cannot prove certification. |
| `leios_tx_recovery_aborted` | Unreachable | unexpected failure escaped the Leios recovery driver |
| `leios_tx_recovery_exits_zero` | Always | Leios recovery driver completed through the SDK wrapper |
| `leios_tx_certified_and_immutable` | Sometimes | a tracked payment belongs to an EB certified by an immutable ranking block, has the expected serialized size, and has the exact expected immutable output; emitted false before evidence is available |
| `leios_eb_tx_size_matches` | Always | the EB's size for a tracked signed transaction matches its serialized byte length |
| `leios_certified_tx_payment_matches` | Always | after immutable certification is proven, the unspent output exists at the private recipient with exactly the expected lovelace and no additional assets |
| `leios_tx_submission_unavailable` | Sometimes, optional | a retryable build/query/submit failure interrupted this invocation |
| `leios_tx_query_unavailable` | Sometimes, optional | the immutable query failed or could not acquire a consistent point; no payment invariant is evaluated |

## `eventually_votes_recorded.py` — private post-fault voting recovery

| Assertion | Type | Meaning |
|---|---|---|
| `eventually_votes entered` | Reachable | recovery check ran |
| `eventually_cold_start` | Unreachable | no readable immutable governance state was obtained throughout the bounded recovery attempts |
| `action_fully_voted_after_recovery` | Sometimes, mandatory | the private recovery InfoAction has recorded votes from the selected registered DRep and SPO at a stable immutable point after faults stopped |
| `eventually_votes_unavailable` | Sometimes, optional | a transient preparation, submission, or query failure interrupted an attempt; never evidence of voting |
| `eventually_aborted` | Unreachable | unexpected recovery failure escaped the retry paths |
| `eventually_votes_exits_zero` | Always | recovery completed through the SDK wrapper |
| `vote_recovery_phase_query` | Sometimes, optional | recovery entered the immutable-query phase |
| `vote_recovery_phase_prepare` | Sometimes, optional | recovery is preparing or replacing its own action |
| `vote_recovery_phase_submit_votes` | Sometimes, optional | recovery reached preparation/submission of the selected role votes |
| `vote_recovery_phase_wait_immutable` | Sometimes, optional | the selected votes are visible only at the volatile tip; this is not successful recovery |

Recovery supplies its own InfoAction instead of requiring other workloads to
leave a voted proposal live at a particular moment. Payment and deposit-return
stake keys, funds, transactions and the locked journal under
`/gov-data/vote_recovery/` belong only to this lane. The network's existing
registered DRep/SPO credentials are voting fixtures; votes target only the
private proposal. No producer registration or global parameter changes occur.

Initial funding and private stake registration remain one atomic transaction.
Funding, proposal and vote transactions are each journalled
with their exact signed bytes before broadcast. They use submission responses
instead of clusterlib's synchronous confirmation loop. Once the private proposal
is visible at the volatile tip, its dependent votes may be submitted immediately;
recovery still succeeds only when both selected votes appear in a fresh stable
immutable governance snapshot. This requires one final confirmation pipeline
instead of a separate k-block wait after each transaction. The CLI's requirement
for an already-registered deposit-return account is retained. No action or vote is
pre-created by another workload, and no setup wait or epoch timing is changed.
Only a successful immutable
query plus immutable transaction expiry permits replacing an absent proposal.
An incompletely voted proposal known to be expired at the immutable epoch is
also replaced, even while it remains listed pending ledger cleanup. An
unavailable query is never an empty live set. Recovery retries submission
and observation for four genesis-derived immutability windows (minimum two
minutes), even when the parallel creators/voters never ran. The mandatory
property is registered before the setup guard and requires a fresh ledger
observation, including on repeated invocations after earlier proposals expire.

## `finally_governance_summary.py` — end-of-run marker, no node calls

| Assertion | Type | Meaning |
|---|---|---|
| `governance_run_completed` | Sometimes | the gov-cli lifecycle reached end-of-test |
| `finally_governance_summary entered` | Reachable | marker ran |

## Opt-in pinned Leios SQLite recovery

Enabled only by workflow input `leios_storage: true` with `mode: leios`.
Conway, scheduled runs and ordinary Leios runs emit none of these properties,
including wrapper assertions. `leios-latest` is rejected because its SQLite
schema can differ from the pinned prototype's `leios.imm.db` and `leios.vol.db`.

The workload observes a dedicated **non-producing**, faulted `storage-node`.
The observer reads that node's socket and database through a read-only mount.
An independent payment stream uses this scenario's own keys, funds and locked
journal under `/gov-data/leios_storage/payments`, and continues through final
recovery. It changes no parameters and never reads the payment tracker's journal
or completion flag. The two scenarios share only the stateless payment builder.
Producer traces establish the actual certified RB's ancestry at this node's
immutable tip. SQLite rows must reconstruct the announced nonempty EB hash;
each closure transaction must match its referenced serialized hash and size.
The immutable partition's wire body hash and big-endian transaction boundaries
are checked against every concatenated transaction. Integrity checks cover both
partitions, including live WAL data.
The first such fingerprint becomes a permanent baseline. In the opt-in scenario,
`first_setup` must verify this baseline before returning: Antithesis suppresses
faults and other commands until that first command completes. Preparation uses
only this scenario's observer, funds and journal, with the same bounded polling
budget as recovery. It does not rely on another workload having run.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_storage entered` | Reachable | the opt-in observer ran |
| `leios_storage_recovery entered` | Reachable | the post-fault recovery driver ran |
| `leios_storage_traffic entered` | Reachable | the scenario's independent payment driver ran |
| `leios_storage_baseline` | Sometimes | a nonempty immutable certified EB body and complete closure were read and verified |
| `leios_storage_restart_observed` | Sometimes | the node socket was recreated after the baseline was recorded |
| `leios_storage_recovered` | Sometimes | after a restart, the baseline still matches and a further complete immutable certified EB lies beyond both the last observed pre-restart head and the first post-restart head |
| `leios_storage_payment_matches` | Always | A private storage-workload payment tied to an immutable certified EB with a complete stored closure has its expected unspent output in the storage node's own immutable ledger. |
| `leios_storage_recovered_payment` | Sometimes | After storage recovery, a fresh immutable query on that recovered node confirms the private certified payment's expected output. |
| `leios_storage_integrity` | Always | a stable SQLite snapshot passes `quick_check`, checked at baseline acquisition and after reopening; a stable corrupt/not-a-database read also fails this invariant |
| `leios_storage_certified_eb_preserved` | Always | once the node catches up to the baseline's certifying slot, its EB body and complete closure still match the original fingerprint |
| `leios_storage_query_unavailable` | Sometimes, optional | a fault interrupted a query or file read; this supplies no recovery evidence |
| `leios_storage_submission_unavailable` | Sometimes, optional | a fault interrupted the scenario's own payment preparation or submission |
| `leios_storage_setup_failed` | Unreachable | opt-in setup could not verify its baseline within its bounded preparation budget; faults must not be released with an unprepared scenario |
| `leios_storage_observation` | Sometimes, optional | stable snapshot diagnostics: socket identity, volatile/immutable tips, baseline, restart boundary and recovery status |

The wrappers use `leios_storage_exits_zero` / `leios_storage_aborted` and
`leios_storage_recovery_exits_zero` / `leios_storage_recovery_aborted` as above.
The traffic wrapper uses `leios_storage_traffic_exits_zero` /
`leios_storage_traffic_aborted`.
Mandatory coverage is registered before the setup guard: missing setup, an
unsupported schema, no post-baseline restart, or no recovery cannot silently
produce a successful storage scenario. Individual read failures remain unknown.
Socket identity and the immutable point are checked around each DB snapshot;
live WAL data is included, and the checker never opens SQLite with `immutable=1`.

Antithesis supplies restarts; the drivers never issue Docker commands or force
faults themselves. This tests recovery from container/process restarts, not
host power-loss durability. The node is not a producer: recovery proves storage
preservation and continued validation, not that this node cast fresh votes.
After faults stop, polling allows four genesis-derived immutability windows
(minimum two minutes), using only this scenario's journal and funds. Previously
recorded recovery cannot end the poll while the latest node probe is unavailable.

Recovery also checks ledger application on the fault target, rather than using
the regular relay's UTxO view as its evidence. Only this scenario's private
payments qualify, with a producer-trace certificate on the target's immutable
chain and a complete SQLite closure. The immutable tip, socket identity and DB
identity must remain stable around the database and UTxO reads. An output once
confirmed immutable is retained as an obligation across restarts; its private
recipient is never spent from. An empty successful UTxO result after such proof
fails the payment invariant; unavailable queries and incomplete evidence remain
unknown. Traffic and terminal observation continue until both storage and a
fresh ledger check succeed. Setup's existing baseline requirement is unchanged.

## Optional valid BLS registration (pinned Leios only)

Disabled unless `LEIOS_BLS_CHECKS=true` and the generated genesis is Leios.
The workflow accepts `leios_bls` only with pinned `leios`; disabled drivers emit
no properties and never create their journal, including on Conway.

| Assertion | Kind | Meaning |
| --- | --- | --- |
| `leios_bls_registered_immutable` | Sometimes, mandatory | The private zero-stake pool's expected BLS key was observed in immutable ledger state. Registered before cold-start guards so missing setup cannot silently skip coverage. |
| `leios_bls_registered_key_matches` | Always | Whenever a well-formed immutable registration is observed, its BLS public key matches the workload's generated key. |
| `leios_bls_unavailable` | Sometimes, optional | Setup/submission/query was unavailable; this is diagnostic, never a registration witness. |
| `leios_bls_setup_failed` | Unreachable | Setup could not prepare a privately funded signed transaction before releasing faults. |
| `leios_bls_submit entered`, `leios_bls_observe entered`, `leios_bls_recovery entered` | Reachable | Enabled driver entry. |
| `leios_bls_submit_aborted`, `leios_bls_observe_aborted`, `leios_bls_recovery_aborted` | Unreachable | Unexpected driver exception outside the absorbed transient paths. |
| `leios_bls_submit_exits_zero`, `leios_bls_observe_exits_zero`, `leios_bls_recovery_exits_zero` | Always | Enabled driver wrapper exits normally. |

Funding is made immutable before preparing the registration. Its exact signed
bytes and expected identity are persisted before any registration submission.
The registration has no expiry, so delayed terminal submission remains valid.
There are no delegation or retirement transactions and no extra producing node.
No volatile acceptance, cached completion flag or query failure counts as an
immutable registration. Recovery keeps submitting and observing for four
genesis-derived immutability windows (minimum two minutes), even if the parallel
driver never ran. Missing evidence still fails the mandatory Sometimes;
transient failures are not assertions about transaction latency during faults.
An empty pool query is pending coverage, not a historical disappearance check.
This scenario does not test invalid proofs, rotation or committee participation.
Active-producer key rotation has a separate opt-in workflow checkbox, documented
below.

## Opt-in active-producer BLS rotation (`leios_bls_rotation`, pinned Leios only)

Disabled by default, this scenario removes p1's pool from genesis, registers it
on-chain during `first_setup.py`, and waits for its original key to become
committee-eligible before faults are released. This is necessary because the
ledger does not allow re-registration of pools whose parameters come from
genesis. It then updates the live p1 pool in place, preserving its parameters.
The exact signed registration update is retried under faults. Once the new key
reaches the Leios committee snapshot, the signer file is replaced. The opt-in
`p1` supervisor restarts the node process when that file changes and records the
loaded key; the existing Leios trace observer must then see `p1` forge a
transaction-carrying endorser block. This checks committee key eligibility and
producer recovery, not key expiry. The registration update is held while the
active `minPoolCost` is above the pool's existing cost, so the rotation never
changes pool economics to make the transaction admissible. Setup waits two
epochs for p1's initial on-chain pool registration and committee seat.

| Assertion | Type | Meaning |
|---|---|---|
| `leios_bls_rotation_registered_key_matches` | Always | The active producer key remains the original key or becomes the exact generated replacement key. |
| `leios_bls_rotation_initial_committee_key_ready` | Sometimes, mandatory | Before faults are released, p1's on-chain registered pool and committee seat both carry the original staged key. |
| `leios_bls_rotation_committee_key_matches` | Always, after activation | The committee seat for `p1` carries the exact replacement key. |
| `leios_bls_rotation_voting_with_new_key` | Sometimes | The committee has the replacement key and the producer supervisor reports that `p1` loaded its matching signing key. |
| `leios_bls_rotation_p1_forged_after_key_reload` | Sometimes | A transaction-carrying endorser block was traced to `p1` after it loaded the new signer. |
| `leios_bls_rotation_complete` | Sometimes, mandatory | Full key-rotation coverage: committee activation, producer signer reload, and a subsequent `p1` endorser block. |
| `leios_bls_rotation_unavailable` | Observational Sometimes | A transient query, signing, or submission failure interrupted this invocation; it is not evidence of successful rotation. |
| `leios_bls_rotation_setup_failed` | Unreachable | Setup could not prepare the isolated funding and signed pool update before faults were released. |
| `leios_bls_rotation_submit entered`, `leios_bls_rotation_recovery entered` | Reachable | Enabled driver entry. |
| `leios_bls_rotation_submit_aborted`, `leios_bls_rotation_recovery_aborted` | Unreachable | Unexpected failure escaped the driver's transient-error path. |
| `leios_bls_rotation_submit_exits_zero`, `leios_bls_rotation_recovery_exits_zero` | Always | Enabled driver wrapper exits normally. |

`p1`'s config volume is writable by `gov-cli` only in this opt-in overlay so
the key replacement can be atomic. Other producers and their config volumes
are unchanged. The separate `p1-bls-rotation-state` volume is used only for
the supervisor's loaded-key marker.

## Optional certified Plutus spends (pinned Leios only)

Requires `LEIOS_PLUTUS_CHECKS=true` and Leios genesis. Disabled drivers emit no
properties and create no private state, including when the flag is forced on
Conway. The workflow rejects the option outside pinned `leios`.

| Assertion | Kind | Meaning |
| --- | --- | --- |
| `leios_plutus_certified_and_immutable` | Sometimes, mandatory | A private valid V3 spend belongs to an EB certified by an RB on the immutable ancestry, and all four checks below pass at a stable immutable read point. Registered before setup guards. |
| `leios_plutus_tx_size_matches` | Always | The certified EB trace's wire reference has the exact signed transaction's size. |
| `leios_plutus_output_matches` | Always | Its immutable recipient output has exactly the expected address and lovelace, without unexpected assets. |
| `leios_plutus_input_consumed` | Always | Its script input is absent at that immutable point. |
| `leios_plutus_collateral_preserved` | Always | Its distinct collateral input remains at the private collateral address with its original amount and no extra assets. |
| `leios_plutus_unavailable` | Sometimes, optional | Preparation, submission, or query was unavailable; diagnostic only. |
| `leios_plutus_setup_failed` | Unreachable | Private immutable script inputs and collateral could not be prepared before releasing faults. |
| `leios_plutus_submit entered`, `leios_plutus_observe entered`, `leios_plutus_recovery entered` | Reachable | Enabled driver entry. |
| `leios_plutus_submit_aborted`, `leios_plutus_observe_aborted`, `leios_plutus_recovery_aborted` | Unreachable | Unexpected exception outside absorbed transient paths. |
| `leios_plutus_submit_exits_zero`, `leios_plutus_observe_exits_zero`, `leios_plutus_recovery_exits_zero` | Always | Enabled wrapper exits normally. |

Setup submits no script spends. Exact signed batches are journalled before any
broadcast; the workload uses separate private funding, collateral and recipient
credentials. Only immutable expiry retires an unproven spend. Ordinary RB
inclusion, an orphan certificate, a cached completion flag, and unavailable or
moving ledger reads never count as success. Saved certificate proofs survive
trace pruning, but observations defer while a replaying relay is behind their
certificate slot. Final recovery supplies new independent batches and observes
for four genesis-derived immutability windows (minimum two minutes). Missing
certified coverage remains a failure; there is no transaction latency invariant
during faults. This tests basic valid V3 execution and collateral preservation,
not invalid proofs/scripts, reference scripts, new builtins, or budget limits.

## Always vs Sometimes: two different questions, both useful

`always` and `sometimes` aren't a strong/weak pair — they check different
things. `always(cond, id)` fails the moment `cond` is false on any single
check: it's for invariants that must hold every time, and a failure means
a real bug. `sometimes(cond, id)` never fails from `cond` being false on
some checks — it only fails if `cond` is true on *none* of them across the
whole run: it's proof that your test workload actually reaches a given
scenario at all.

That second question has teeth of its own. If a code change silently broke
vote submission so it never actually landed on-chain, no exception would
fire and no `always` would trip — `vote_recorded_drep` would just quietly
stop firing. A `sometimes` that goes from reliably green to never-hit
across several runs is exactly the signal that catches that kind of
regression, even though it never "fails" in the traditional sense.

Most of the `sometimes` properties above are `sometimes` by design, not by
oversight - either they record both sides of a branch on purpose
(`info_action_created`'s True/False pair, `chain_stalled_under_fault` vs
`chain_producing`), describe states that are only sometimes expected to be
true (`actions_live`, `action_majority_reached`, `action_near_expiry`), or
are checked with enough propagation lag under fault injection that
demanding they hold on every single check would produce false-positive
failures on healthy runs (`vote_recorded_<kind>`). None of these should
become `always`.

`action_near_expiry` is marked `must_hit=False` (recorded, but never fails
a run on its own): with `govActionLifetime=2` (cardonnay's default, shared
with `TreasuryWithdrawals`/`ParameterChange` so not something to shrink
just for this one property) and moog's `DURATION` hard-capped at 3h, an
action created right after `first_setup`'s 1-epoch wait only reaches its
`expiresAfter` epoch at epoch 4 - never reached within the ~3.6-epoch
budget a 3h run allows. That's a real timing-budget ceiling, not a driver
bug, so treating it as a required hit would just fail every run forever
regardless of what the drivers do.

The properties that genuinely are invariants - must hold on every check,
no exceptions - are the **Always** ones: `govstate_well_formed`,
`committee_quorum_maintained`, `special_drep_<name>_delegation_stable`,
`relay_reachable_under_fault`, and `treasury_withdrawal_no_overpay` —
plus any `unreachable` id that fires at all.

Note: this testnet also inherits generic consensus-safety properties
from the shared tracer-sidecar tooling (reused from the `master`
testnet), not defined in this repo — e.g. `cluster fork depth < k`. Those
show up in the Antithesis report's Properties panel too, under a
different source (`tracer-sidecar.example`'s own SDK), not in this file.

The sidecar is pinned to upstream `08d3c68` ([fix #255](https://github.com/cardano-foundation/cardano-node-antithesis/pull/255)).
Its fork depth measures the rollback a host needs to follow the longest observed
chain; a host merely behind on that chain contributes zero. A genuine fork at
or above `k` still fails `cluster fork depth < k`. The sidecar and genesis
generator share the single `SECURITY_PARAM` value in Compose (`150`), rather
than the sidecar's master-testnet default of `432`. This check needs observed
ancestry; it does not establish safety when the necessary ancestry is missing.

The image retains the existing required sidecar properties and adds optional
`cluster_fork_depth_<n>_observed` diagnostics for `n = 2, 3, 5, 10, 50, 100, 200`.
These are Sometimes assertions with `must_hit=false`: they report observed fork
depths without requiring those depths to occur. Its Amaru-specific checks are
not enabled in this testnet.

## Opt-in Dijkstra batches (`dijkstra_checks`, pinned Leios only)

Conway and runs without the option emit no Dijkstra properties. Each scenario
owns its keys, funding outputs, reference scripts and locked journal. The
negative batch and its positive control use separate inputs. No workload changes
global protocol parameters. `first_dijkstra.py` prepares immutable private inputs
before faults through an unscheduled helper called by the sole `first_setup.py`
entrypoint. The parallel driver and terminal recovery keep submitting the same
signed candidates. Each case has a separate operation allowance, charged for
CLI deadlines, funding confirmation, faucet-lock waits and recovery sleeps.

| Assertion | Type | Meaning |
|---|---|---|
| `dijkstra_atomicity_invalid_has_no_effects` | Always | A balanced batch with an undersized output in its later child leaves every input unchanged and creates neither parent nor child outputs at an immutable point. |
| `dijkstra_atomicity_valid_effects_exact` | Always, after any immutable effect | The independent valid two-child control has every exact output and consumes all its inputs atomically. |
| `dijkstra_atomicity_exercised` | Sometimes | The node reported the specific minimum-output rejection and the independent valid control reached the exact immutable ledger state. |
| `dijkstra_timelock_invalid_has_no_effects` | Always | A child whose lower bound fails the shared native timelock has no immutable effects, even though its parent's bound satisfies it. |
| `dijkstra_timelock_valid_effects_exact` | Always, after any immutable effect | Reversing the bounds succeeds with the child's bound; outputs and consumed inputs are exact, and the parent's reference-script UTxO is unchanged. |
| `dijkstra_timelock_exercised` | Sometimes | The specific script rejection was observed and the independent valid control became immutable. Both bounds are in the past; the script is supplied only by the parent's reference input. |
| `dijkstra_<atomicity/timelock>_unavailable` | Observational Sometimes | A CLI, submission or ledger query was unavailable. Transport errors are not evidence of rejection or atomicity. |
| `dijkstra_setup_failed` | Unreachable | Private inputs or signed batches could not be prepared within the bounded pre-fault setup budget. |

`dijkstra_setup entered`, `dijkstra_driver entered`, and `dijkstra_recovery entered`
are reachability markers. The two scheduled drivers have standard `*_aborted`
and `*_exits_zero` scaffolding. Immutable tip hashes must match before and after each UTxO
query. Unknown or moving snapshots postpone observation; missing coverage remains
a failure rather than being silently skipped.

These are ledger batch checks under Antithesis faults, not a claim that the
transactions passed through a certified EB. Existing Leios certified-payment,
propagation, BLS, Plutus and storage properties retain that separate coverage.
