"""Private Dijkstra batches: exact immutable effects, with independent controls."""

from __future__ import annotations

import collections.abc as cabc
import contextlib
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import time

import helper_gov as g
import helper_leios_transactions as leios
import helper_sdk as sdk
from cardano_clusterlib import clusterlib
from cardano_clusterlib import consts
from cardano_clusterlib import exceptions

CASES = ("atomicity", "timelock")
AMOUNT = 20_000_000
FEE = 500_000


class BudgetExhaustedError(TimeoutError):
    """The conservative operation allowance has been consumed."""


class Budget:
    def __init__(self, seconds: float) -> None:
        self.remaining = seconds

    def reserve(self, seconds: float) -> None:
        if seconds > self.remaining:
            self.remaining = 0
            msg = "Dijkstra operation budget exhausted"
            raise BudgetExhaustedError(msg)
        self.remaining -= seconds

    def sleep(self, seconds: float) -> None:
        self.reserve(seconds)
        time.sleep(seconds)


def confirmation_seconds() -> float:
    c = g.make_cluster()
    return int(c.genesis["securityParam"]) * c.slot_length / float(c.genesis["activeSlotsCoeff"])


def setup_seconds() -> float:
    return max(900, 4 * confirmation_seconds())


def recovery_seconds() -> float:
    return max(600, 4 * confirmation_seconds())


def enabled() -> bool:
    return os.environ.get("DIJKSTRA_CHECKS") == "true" and leios.enabled()


def root(case: str) -> pathlib.Path:
    if case not in CASES:
        msg = "unknown Dijkstra scenario"
        raise ValueError(msg)
    return g.GOV / f"dijkstra_{case}"


def save(directory: pathlib.Path, state: dict) -> None:
    temporary = directory / "tracking.tmp"
    temporary.write_text(json.dumps(state))
    temporary.replace(directory / "tracking.json")


@contextlib.contextmanager
def locked(case: str) -> cabc.Iterator[dict | None]:
    directory = root(case)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "tracking.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
            return
        try:
            path = directory / "tracking.json"
            state = json.loads(path.read_text()) if path.exists() else {}
            yield state
            save(directory, state)
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def cluster(budget: Budget | None = None) -> clusterlib.ClusterLib:
    """One bounded CLI attempt; scheduling and recovery own the retries."""
    instance = g.make_cluster()
    allowance = budget if budget is not None else Budget(120)

    def cli(
        cli_args: list[str], timeout: float | None = None, add_default_args: bool = True
    ) -> clusterlib.CLIOut:
        args = [str(arg) for arg in cli_args if arg != consts.SUBCOMMAND_MARK]
        if add_default_args:
            args = ["cardano-cli", instance.command_era, *args]
        seconds = min(float(timeout or 3), 3)
        maximum = seconds + 2
        allowance.reserve(maximum)
        result = subprocess.run(
            ["timeout", "--kill-after=1s", f"{seconds}s", *args],
            capture_output=True,
            timeout=maximum,
            check=False,
        )
        if result.returncode:
            raise exceptions.CLIError(result.stderr.decode(errors="replace")[:2000])
        return clusterlib.CLIOut(result.stdout, result.stderr)

    instance.cli = cli
    instance.dijkstra_allowance = allowance

    def submit_confirmed(
        tx_file: pathlib.Path, txins: list[clusterlib.UTXOData], **_kwargs: object
    ) -> str:
        # g.build_sign_submit keeps the faucet lock around this call. Avoid
        # clusterlib's uncharged nested block waits while keeping that guarantee.
        while True:
            if not instance.g_query.get_utxo(utxo=txins):
                return ""
            with contextlib.suppress(exceptions.CLIError):
                instance.g_transaction.submit_tx_bare(tx_file=tx_file)
            allowance.sleep(5)

    instance.g_transaction.submit_tx = submit_confirmed
    return instance


def fixtures(c: clusterlib.ClusterLib, case: str, state: dict) -> None:
    if state.get("accounts"):
        return
    directory = root(case)
    accounts = {}
    for lane in ("invalid", "valid"):
        accounts[lane] = {}
        for name in ("owner", "second", "sponsor", "recipient", "other_recipient"):
            # Unique filenames also make interrupted key creation harmless.
            rec = c.g_address.gen_payment_addr_and_keys(
                name=f"{lane}_{name}_{g.unique_token()}", destination_dir=directory
            )
            accounts[lane][name] = {
                "address": rec.address,
                "skey": str(rec.skey_file),
                "vkey": str(rec.vkey_file),
            }
    if case == "timelock":
        lock_slot = max(2, c.g_query.get_slot_no())
        for lane, lane_accounts in accounts.items():
            script = directory / f"{lane}.script"
            script.write_text(
                json.dumps(
                    {
                        "type": "all",
                        "scripts": [
                            {
                                "type": "sig",
                                "keyHash": c.g_address.get_payment_vkey_hash(
                                    payment_vkey_file=lane_accounts["owner"]["vkey"]
                                ),
                            },
                            {"type": "after", "slot": lock_slot},
                        ],
                    }
                )
            )
            lane_accounts["script"] = {
                "file": str(script),
                "address": c.g_address.gen_payment_addr(
                    addr_name=f"{lane}_locked",
                    payment_script_file=script,
                    destination_dir=directory,
                ),
            }
        state["lock_slot"] = lock_slot
    state["accounts"] = accounts
    save(directory, state)


def stable_utxos(c: clusterlib.ClusterLib, refs: list[str]) -> tuple[dict, dict]:
    """Reject torn observations and unknown schemas, rather than treating them as absence."""
    before = json.loads(c.g_query.query_cli(["tip"], cli_sub_args=["--immutable-tip"]))
    args = ["utxo", "--output-json"]
    for ref in refs:
        args += ["--tx-in", ref]
    utxos = json.loads(c.g_query.query_cli(args, cli_sub_args=["--immutable-tip"]))
    after = json.loads(c.g_query.query_cli(["tip"], cli_sub_args=["--immutable-tip"]))
    if (
        not isinstance(utxos, dict)
        or not isinstance(before.get("slot"), int)
        or not before.get("hash")
        or before["hash"] != after.get("hash")
    ):
        msg = "unavailable or moving immutable Dijkstra view"
        raise ValueError(msg)
    return before, utxos


def reference(utxo: clusterlib.UTXOData) -> str:
    return f"{utxo.utxo_hash}#{utxo.utxo_ix}"


def funding(c: clusterlib.ClusterLib, case: str, state: dict) -> bool:
    directory = root(case)
    record = state.get("funding")
    if record:
        refs = [f"{record['txid']}#{i}" for i in range(record["count"])]
        tip, found = stable_utxos(c, refs)
        if all(ref in found for ref in refs):
            return True
        if tip["slot"] <= record["expiry"]:
            c.g_transaction.submit_tx_bare(tx_file=directory / "funding.signed")
            return False
    outputs = []
    for accounts in state["accounts"].values():
        outputs.append(clusterlib.TxOut(address=accounts["sponsor"]["address"], amount=AMOUNT))
        if case == "atomicity":
            outputs += [
                clusterlib.TxOut(address=accounts[name]["address"], amount=AMOUNT)
                for name in ("owner", "second")
            ]
        else:
            outputs += [
                clusterlib.TxOut(address=accounts["script"]["address"], amount=AMOUNT),
                clusterlib.TxOut(
                    address=accounts["second"]["address"],
                    amount=AMOUNT,
                    reference_script_file=pathlib.Path(accounts["script"]["file"]),
                ),
            ]
    expiry = c.g_query.get_slot_no() + min(c.epoch_length, 1500)

    def remember(txid: str) -> None:
        state["funding"] = {"txid": txid, "count": len(outputs), "expiry": expiry}
        save(directory, state)

    c.dijkstra_allowance.reserve(120)  # helper_gov.faucet_lock has a 120-second cap.
    g.build_sign_submit(
        c,
        f"dijkstra_{case}_{g.unique_token()}",
        txouts=outputs,
        invalid_hereafter=expiry,
        submission_file=directory / "funding.signed",
        before_submit=remember,
        # Keep the faucet lock until its input is spent, as other workloads do.
        # Releasing it at mempool acceptance races the next faucet user.
        wait_for_confirmation=True,
    )
    return False


def build(c: clusterlib.ClusterLib, case: str, state: dict) -> None:
    """Build both lanes before broadcasting; positive and negative inputs never overlap."""
    directory = root(case)
    batches = {}
    funding_id = state["funding"]["txid"]
    for lane, accounts in state["accounts"].items():
        valid = lane == "valid"
        expected = {}
        inputs = []
        references = []
        children = []
        name = f"{lane}_{g.unique_token()}"

        def owned(address: str) -> list[clusterlib.UTXOData]:
            found = [
                u
                for u in c.g_query.get_utxo(address=address)
                if u.utxo_hash == funding_id and u.coin == "lovelace"
            ]
            if len(found) != 1 or found[0].amount != AMOUNT:
                msg = "private Dijkstra funding not yet available"
                raise ValueError(msg)
            return found

        if case == "atomicity":
            spends = [
                (accounts["owner"]["address"], accounts["owner"], "recipient", 5_000_000),
                (
                    accounts["second"]["address"],
                    accounts["second"],
                    "other_recipient",
                    5_000_000 if valid else 1,
                ),
            ]
        else:
            spends = [(accounts["script"]["address"], accounts["owner"], "recipient", AMOUNT)]
            references = owned(accounts["second"]["address"])
        for index, (address, signer, target, amount) in enumerate(spends):
            txins = owned(address)
            inputs += txins
            outputs = [clusterlib.TxOut(address=accounts[target]["address"], amount=amount)]
            if amount < AMOUNT:
                outputs.append(clusterlib.TxOut(address=signer["address"], amount=AMOUNT - amount))
            body = c.g_sub_transaction.build_raw_tx_bare(
                out_file=directory / f"{name}_{index}.body",
                txins=txins,
                txouts=outputs,
                **(
                    {"invalid_before": state["lock_slot"] - (not valid)}
                    if case == "timelock"
                    else {}
                ),
            )
            signed = c.g_sub_transaction.sign_tx(
                sub_tx_file=body.out_file,
                tx_name=f"{name}_{index}",
                signing_key_files=[signer["skey"]],
                destination_dir=directory,
            )
            txid = c.g_sub_transaction.get_txid(signed_sub_tx_file=signed)
            children.append(signed)
            for i, out in enumerate(outputs):
                expected[f"{txid}#{i}"] = {
                    "address": out.address,
                    "value": {"lovelace": out.amount},
                }
        sponsor = accounts["sponsor"]
        sponsor_inputs = owned(sponsor["address"])
        inputs += sponsor_inputs
        parent = c.g_transaction.build_raw_tx(
            src_address=sponsor["address"],
            tx_name=name,
            txins=sponsor_inputs,
            txouts=[clusterlib.TxOut(address=sponsor["address"], amount=AMOUNT - FEE)],
            fee=FEE,
            sub_transaction_files=children,
            readonly_reference_txins=references,
            destination_dir=directory,
            **({"invalid_before": state["lock_slot"] - valid} if case == "timelock" else {}),
        )
        signed = c.g_transaction.sign_tx(
            tx_body_file=parent.out_file,
            tx_name=name,
            signing_key_files=[sponsor["skey"]],
            destination_dir=directory,
        )
        txid = c.g_transaction.get_txid(tx_body_file=parent.out_file)
        expected[f"{txid}#0"] = {"address": sponsor["address"], "value": {"lovelace": AMOUNT - FEE}}
        input_refs = [reference(u) for u in inputs]
        reference_refs = [reference(u) for u in references]
        _, before = stable_utxos(c, input_refs + reference_refs)
        if set(before) != set(input_refs + reference_refs):
            msg = "private inputs not all immutable"
            raise ValueError(msg)
        batches[lane] = {
            "signed": str(signed),
            "inputs": input_refs,
            "references": reference_refs,
            "before": before,
            "outputs": expected,
            "txid": txid,
        }
    state["batches"] = batches
    save(directory, state)


def observe(c: clusterlib.ClusterLib, case: str, state: dict) -> bool:
    batches = state["batches"]
    refs = [
        ref
        for batch in batches.values()
        for ref in batch["inputs"] + batch["references"] + list(batch["outputs"])
    ]
    tip, found = stable_utxos(c, refs)
    invalid = batches["invalid"]
    unchanged = all(found.get(ref) == data for ref, data in invalid["before"].items())
    atomic = unchanged and not any(ref in found for ref in invalid["outputs"])
    details = {"immutable_hash": tip["hash"], "invalid_txid": invalid["txid"]}
    sdk.always(atomic, f"dijkstra_{case}_invalid_has_no_effects", details)
    valid = batches["valid"]
    # Absence before confirmation is not a failure. Once any effect is immutable,
    # the complete batch must be present in that same immutable view.
    touched = any(ref in found for ref in valid["outputs"]) or any(
        ref not in found for ref in valid["inputs"]
    )
    touched = touched or any(found.get(ref) != valid["before"][ref] for ref in valid["references"])
    exact = all(
        found.get(ref, {}).get("address") == out["address"]
        and found.get(ref, {}).get("value") == out["value"]
        for ref, out in valid["outputs"].items()
    )
    exact = exact and not any(ref in found for ref in valid["inputs"])
    exact = exact and all(found.get(ref) == valid["before"][ref] for ref in valid["references"])
    if touched:
        sdk.always(exact, f"dijkstra_{case}_valid_effects_exact", details)
    complete = atomic and exact and state.get("rejection_observed", False)
    sdk.sometimes(complete, f"dijkstra_{case}_exercised", details)
    return complete


def tick(case: str, budget: Budget | None = None) -> bool:
    sdk.sometimes(False, f"dijkstra_{case}_exercised")
    if not g.SETUP_MARKER.exists():
        return False
    try:
        with locked(case) as state:
            if state is None:
                return False
            c = cluster(budget)
            if not prepare(c, case, state):
                return False
            complete = observe(c, case, state)
            # Recheck negative safety even after the control has completed.
            invalid = state["batches"]["invalid"]
            try:
                c.g_transaction.submit_tx_bare(tx_file=invalid["signed"])
            except BudgetExhaustedError:
                raise
            except Exception as exc:  # noqa: BLE001
                expected = (
                    "OutputTooSmallUTxO"
                    if case == "atomicity"
                    else "ScriptWitnessNotValidatingUTXOW"
                )
                if expected in str(exc):
                    state["rejection_observed"] = True
                    save(root(case), state)
            if not complete:
                c.g_transaction.submit_tx_bare(tx_file=state["batches"]["valid"]["signed"])
            return complete
    except BudgetExhaustedError:
        raise
    except Exception as exc:  # noqa: BLE001
        sdk.sometimes(True, f"dijkstra_{case}_unavailable", {"error": str(exc)}, must_hit=False)
        return False


def prepare(c: clusterlib.ClusterLib, case: str, state: dict) -> bool:
    fixtures(c, case, state)
    if not state.get("batches"):
        if not funding(c, case, state):
            return False
        build(c, case, state)
    return True


def setup_case(case: str) -> bool:
    budget = Budget(setup_seconds())
    interval = max(5, confirmation_seconds() / 2)
    sdk.sometimes(False, f"dijkstra_{case}_exercised")
    while budget.remaining:
        try:
            with locked(case) as state:
                if state is not None and prepare(cluster(budget), case, state):
                    return True
        except BudgetExhaustedError:
            break
        except Exception as exc:  # noqa: BLE001
            sdk.sometimes(True, f"dijkstra_{case}_unavailable", {"error": str(exc)}, must_hit=False)
        try:
            budget.sleep(interval)
        except BudgetExhaustedError:
            break
    return False


def prepare_external() -> bool:
    """Keep the sole first_ entrypoint, selecting new Python only for this helper."""
    if not enabled():
        return True
    sdk.reachable("dijkstra_setup entered")
    try:
        result = subprocess.run(
            ["dijkstra-python", str(pathlib.Path(__file__).resolve()), "--prepare"],
            capture_output=True,
            text=True,
            timeout=len(CASES) * setup_seconds() + 30,
            check=False,
        )
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        if result.returncode == 0 and json.loads(result.stdout)["prepared"]:
            return True
    except Exception as exc:  # noqa: BLE001
        print(f"Dijkstra preparation unavailable: {exc}", file=sys.stderr)
    sdk.unreachable("dijkstra_setup_failed")
    return False


if __name__ == "__main__":
    if sys.argv[1:] != ["--prepare"]:
        msg = "helper_dijkstra accepts only --prepare"
        raise ValueError(msg)
    # Evaluate both, even if the first scenario cannot be prepared.
    results = [setup_case(case) for case in CASES]
    print(json.dumps({"prepared": all(results)}))
