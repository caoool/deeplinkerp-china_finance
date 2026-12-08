import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from china_finance.services import voucher


class SubcontractingReceiptSnapshotTest(unittest.TestCase):
	def setUp(self):
		self.receipt = SimpleNamespace(doctype="Subcontracting Receipt", name="SCR-test", docstatus=1)

	def test_submitted_receipt_uses_existing_posting_snapshot(self):
		with patch.object(voucher, "create_voucher_from_source") as create:
			voucher.on_gl_source_submit(self.receipt)
		create.assert_called_once_with(self.receipt, "Posting")

	def test_existing_receipts_are_not_silently_backfilled(self):
		frappe = Mock()
		frappe.db.sql.return_value = []
		with patch.object(voucher, "frappe", frappe), patch.object(voucher, "get_company_settings"):
			voucher.backfill_enabled_company_vouchers("Test Company")
		parameters = frappe.db.sql.call_args.args[1]
		self.assertIn("Stock Entry", parameters["voucher_types"])
		self.assertNotIn("Subcontracting Receipt", parameters["voucher_types"])

	def test_receipt_without_gl_is_not_reported_missing(self):
		frappe = Mock()
		frappe.db.exists.return_value = False
		with (
			patch.object(voucher, "frappe", frappe),
			patch.object(voucher, "_get_source_document", return_value=self.receipt),
			patch.object(voucher, "get_company"),
			patch.object(voucher, "get_company_settings", return_value=SimpleNamespace(activation_date="2026-01-01")),
			patch.object(voucher, "get_posting_date", return_value=voucher.getdate("2026-02-01")),
		):
			state = voucher.get_source_snapshot_status(self.receipt.doctype, self.receipt.name)
		self.assertEqual(state, {"not_applicable": True})
		frappe.db.exists.assert_called_once_with(
			"GL Entry",
			{"voucher_type": self.receipt.doctype, "voucher_no": self.receipt.name, "is_cancelled": 0},
		)
