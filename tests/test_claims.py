import unittest
from unittest.mock import Mock

from src.claims.service import ClaimsService


class ClaimsTests(unittest.TestCase):
    def setUp(self):
        self.policy = Mock(return_value={
            "status": "active", "coverage_cents": 100000,
            "deductible_cents": 10000,
        })
        self.fraud = Mock(return_value={"score": 10})
        self.payout = Mock(side_effect=lambda claim_id, amount: {
            "claim_id": claim_id, "amount_cents": amount,
        })
        self.service = ClaimsService(self.policy, self.fraud, self.payout)

    def test_partial_payment_and_retry(self):
        result = self.service.adjudicate("CL-1", "P-1", 50000)
        self.assertEqual(result["paid_cents"], 40000)
        self.assertEqual(result["status"], "partially_paid")
        self.assertEqual(result, self.service.adjudicate("CL-1", "P-1", 50000))
        self.payout.assert_called_once_with("CL-1", 40000)

    PREFIX = "Your claim was paid less than requested: "

    def test_deductible_only_explanation(self):
        r = self.service.adjudicate("CL-1", "P-1", 50000)
        self.assertEqual(r["unpaid_cents"], 10000)
        self.assertEqual(r["reason_codes"], ["deductible"])
        self.assertEqual(r["message"], self.PREFIX + "requested 50000 cents, "
                         "paid 40000 cents, unpaid 10000 cents. Reason: deductible.")

    def test_coverage_limit_only_explanation(self):
        self.policy.return_value["deductible_cents"] = 0
        r = self.service.adjudicate("CL-1", "P-1", 150000)
        self.assertEqual(r["paid_cents"], 100000)
        self.assertEqual(r["unpaid_cents"], 50000)
        self.assertEqual(r["reason_codes"], ["coverage_limit"])
        self.assertEqual(r["message"], self.PREFIX + "requested 150000 cents, "
                         "paid 100000 cents, unpaid 50000 cents. "
                         "Reason: coverage limit.")

    def test_both_reasons_explanation(self):
        r = self.service.adjudicate("CL-1", "P-1", 200000)
        self.assertEqual(r["unpaid_cents"], 100000)
        self.assertEqual(r["reason_codes"], ["deductible", "coverage_limit"])
        self.assertEqual(r["message"], self.PREFIX + "requested 200000 cents, "
                         "paid 100000 cents, unpaid 100000 cents. "
                         "Reasons: deductible and coverage limit.")

    def test_boundary_is_deductible_only(self):
        r = self.service.adjudicate("CL-1", "P-1", 110000)
        self.assertEqual(r["reason_codes"], ["deductible"])

    def test_retrieval_and_retry_match_after_policy_change(self):
        r = self.service.adjudicate("CL-1", "P-1", 200000)
        self.policy.return_value = {"status": "active", "coverage_cents": 1,
                                    "deductible_cents": 0}
        self.assertEqual(self.service.get_claim("CL-1"), r)
        self.assertEqual(self.service.adjudicate("CL-1", "P-1", 200000), r)
        self.payout.assert_called_once_with("CL-1", 100000)

    def test_reason_codes_copy_isolated(self):
        r = self.service.adjudicate("CL-1", "P-1", 50000)
        r["reason_codes"].append("x")
        self.assertEqual(self.service.get_claim("CL-1")["reason_codes"],
                         ["deductible"])
        retry = self.service.adjudicate("CL-1", "P-1", 50000)
        retry["reason_codes"].clear()
        self.assertEqual(self.service.get_claim("CL-1")["reason_codes"],
                         ["deductible"])

    def test_non_partial_results_have_no_explanation(self):
        keys = {"unpaid_cents", "reason_codes", "message"}
        self.policy.return_value["deductible_cents"] = 0
        paid = self.service.adjudicate("CL-P", "P-1", 50000)
        self.assertEqual(paid["status"], "paid")
        denied_policy = {"status": "active", "coverage_cents": 100000,
                         "deductible_cents": 10000}
        self.policy.return_value = denied_policy
        denied = self.service.adjudicate("CL-D", "P-1", 10000)
        self.assertEqual(denied["status"], "denied")
        self.fraud.return_value = {"score": 90}
        review = self.service.adjudicate("CL-M", "P-1", 50000)
        for cid, res in (("CL-P", paid), ("CL-D", denied), ("CL-M", review)):
            self.assertFalse(keys & set(res))
            self.assertFalse(keys & set(self.service.get_claim(cid)))

    def test_conflict_keeps_stored_explanation(self):
        r = self.service.adjudicate("CL-1", "P-1", 50000)
        with self.assertRaises(ValueError):
            self.service.adjudicate("CL-1", "P-1", 60000)
        self.assertEqual(self.service.get_claim("CL-1"), r)

    def test_payout_mismatch_stores_nothing(self):
        self.payout.side_effect = None
        self.payout.return_value = {"claim_id": "CL-1", "amount_cents": 1}
        with self.assertRaises(ValueError):
            self.service.adjudicate("CL-1", "P-1", 50000)
        with self.assertRaises(LookupError):
            self.service.get_claim("CL-1")

    def test_coverage_cap(self):
        self.assertEqual(
            self.service.adjudicate("CL-1", "P-1", 200000)["paid_cents"], 100000
        )

    def test_manual_review(self):
        self.fraud.return_value = {"score": 80}
        self.assertEqual(
            self.service.adjudicate("CL-1", "P-1", 50000)["status"], "manual_review"
        )
        self.payout.assert_not_called()

    def test_denied(self):
        self.assertEqual(
            self.service.adjudicate("CL-1", "P-1", 10000)["status"], "denied"
        )
        self.payout.assert_not_called()

    def test_conflict(self):
        self.service.adjudicate("CL-1", "P-1", 50000)
        with self.assertRaises(ValueError):
            self.service.adjudicate("CL-1", "P-1", 60000)

    def test_dependency_error_propagates(self):
        self.policy.side_effect = LookupError("Policy unavailable")
        with self.assertRaises(LookupError):
            self.service.adjudicate("CL-1", "P-1", 50000)
        self.payout.assert_not_called()

    def test_missing_claim(self):
        with self.assertRaises(LookupError):
            self.service.get_claim("unknown")
