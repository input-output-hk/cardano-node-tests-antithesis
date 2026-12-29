"""Exercise pre-fault payment funding with ambiguous node responses."""

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(
    0,
    str(
        pathlib.Path(__file__).resolve().parents[1]
        / "components/gov-cli/composer/governance-python"
    ),
)
import first_setup as setup


class PaymentFunding(unittest.TestCase):
    def setUp(self) -> None:
        self.root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, ANTITHESIS_OUTPUT_DIR=str(self.root)))
        self.enterContext(mock.patch.multiple(setup.g, PAYMENT_POOL=self.root, NUM_PAYMENT_ADDRS=2))
        self.enterContext(mock.patch.object(setup.time, "sleep"))
        self.enterContext(mock.patch.object(setup.g, "unique_token", return_value="token"))
        self.build = self.enterContext(mock.patch.object(setup.g, "build_sign_submit"))
        self.cluster = mock.Mock()
        self.query = self.cluster.g_query.get_utxo
        self.submit = self.cluster.g_transaction.submit_tx_bare
        self.signed = self.root / "funding.signed"
        self.outputs = []
        for i in range(2):
            name = f"addr_{i}"
            for suffix in ("vkey", "skey", "addr"):
                (self.root / f"{name}.{suffix}").write_text(name)
            self.outputs.append(
                mock.Mock(address=name, coin="lovelace", amount=setup.g.PAYMENT_ADDR_FUND)
            )

    def test_lost_response_then_reentry_does_not_spend_twice(self) -> None:
        def lose_response(*_args: object, **kwargs: object) -> None:
            assert kwargs["submission_file"] == self.signed
            self.signed.write_bytes(b"signed transaction")
            msg = "relay disconnected"
            raise OSError(msg)

        self.build.side_effect = lose_response
        self.query.side_effect = [[], OSError("tip unavailable"), self.outputs, self.outputs]
        assert setup._fund_payment_pool(self.cluster)
        assert setup._fund_payment_pool(self.cluster)
        self.build.assert_called_once()
        self.submit.assert_not_called()
        self.cluster.g_address.gen_payment_key_pair.assert_not_called()

    def test_restart_replays_only_saved_transaction(self) -> None:
        self.signed.write_bytes(b"original")
        self.query.side_effect = [[], self.outputs]
        assert setup._fund_payment_pool(self.cluster)
        self.submit.assert_called_once_with(tx_file=self.signed)
        self.build.assert_not_called()

    def test_transient_build_error_before_signing_can_retry(self) -> None:
        self.build.side_effect = [OSError("faucet unavailable"), "txid"]
        self.query.side_effect = [[]] * 7 + [self.outputs]
        assert setup._fund_payment_pool(self.cluster)
        assert self.build.call_count == 2

    def test_relay_catches_up_after_ten_minutes_of_unconfirmed_submissions(self) -> None:
        self.signed.write_bytes(b"original")
        self.query.side_effect = [[]] * (660 // setup.PAYMENT_POLL_SECONDS) + [self.outputs]
        self.submit.side_effect = OSError("transaction already pending")
        assert setup._fund_payment_pool(self.cluster)
        assert self.submit.call_count > 20
        self.build.assert_not_called()

    def test_partial_or_unknown_funding_fails_with_sdk_evidence(self) -> None:
        self.query.side_effect = [self.outputs[:1]] + [
            OSError("relay offline")
        ] * setup.PAYMENT_POLLS
        assert not setup._fund_payment_pool(self.cluster)
        self.build.assert_not_called()
        self.submit.assert_not_called()
        event = json.loads((self.root / "sdk.jsonl").read_text())["antithesis_assert"]
        assert event["id"] == "payment_pool_funding_failed"
        assert event["condition"] is False
        assert event["details"]["funded"] == 1
        assert event["details"]["expected"] == 2
        assert "relay offline" in event["details"]["last_error"]
