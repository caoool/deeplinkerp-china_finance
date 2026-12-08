from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from frappe import _dict

from china_finance.overrides import subcontracting_receipt as posting


def entry(account, against, debit=0, credit=0):
	return _dict(account=account, against=against, debit=debit, credit=credit, account_currency="CNY")


class NativeMaterialEntries:
	doctype = "Subcontracting Receipt"
	name = "RECEIPT"

	def get(self, key):
		return self.policy if key == posting.POLICY_FIELD else None

	def get_inventory_account_dict(self, item, account_map):
		return {"account": "Finished Goods"}

	def get_company_default(self, fieldname, ignore_validation=False):
		return "Valuation Adjustment"

	def add_gl_entry(self, gl_entries, account, debit, credit, against_account, **kwargs):
		gl_entries.append(entry(account, against_account, debit, credit))

	def _make_supplied_items_gl_entries(self, gl_entries, item, supplied_items, inventory_account_map, remarks):
		for material in supplied_items:
			gl_entries.extend([
				entry(material.inventory, material.expense, credit=material.amount),
				entry(material.expense, material.inventory, debit=material.amount),
			])


class Receipt(posting.DirectSubcontractingMaterialTransfer, NativeMaterialEntries):
	pass


class TestSubcontractingDirectGL(TestCase):
	def calculate(self, *, stock=85, service=25, amount=None, material_values=(60,), policy=1):
		receipt = Receipt()
		receipt.policy = policy
		item = _dict(
			name="LINE", warehouse="Finished Warehouse", qty=1, rate=85,
			amount=stock if amount is None else amount, expense_account="Manufacturing Expense",
			service_expense_account="Processing Accrual", precision=lambda fieldname: 2,
		)
		materials = [
			_dict(inventory=f"Supplied Inventory {i}", expense=f"Raw Expense {i}", amount=value)
			for i, value in enumerate(material_values, 1)
		]
		previous = entry("Earlier Item", "Other", debit=5)
		entries = [
			previous,
			entry("Finished Goods", "Manufacturing Expense", debit=stock),
			entry("Manufacturing Expense", "Finished Goods", credit=stock - service),
			entry("Processing Accrual", "Finished Goods", credit=service),
		]
		loss = item.amount - stock
		if loss:
			entries.extend([
				entry("Valuation Adjustment", "Manufacturing Expense", credit=loss),
				entry("Manufacturing Expense", "Valuation Adjustment", debit=loss),
			])
		with (
			patch.object(posting, "frappe", SimpleNamespace(db=SimpleNamespace(get_value=Mock(return_value=stock)))),
			patch("frappe.get_system_settings", return_value="Banker's Rounding (legacy)"),
		):
			receipt._make_supplied_items_gl_entries(entries, item, materials, {}, "Stock posting")
		self.assertIs(entries[0], previous)
		return entries[1:]

	def test_receipt_posts_material_directly_from_multiple_inventory_accounts(self):
		self.assertEqual(self.calculate(material_values=(20, 40)), [
			entry("Finished Goods", "Supplied Inventory 1, Supplied Inventory 2, Processing Accrual", debit=85),
			entry("Processing Accrual", "Finished Goods", credit=25),
			entry("Supplied Inventory 1", "Finished Goods", credit=20),
			entry("Supplied Inventory 2", "Finished Goods", credit=40),
		])

	def test_signed_entries_are_preserved_for_a_return(self):
		entries = self.calculate(stock=-85, service=-25, material_values=(-60,))
		self.assertEqual([(row.account, row.debit, row.credit) for row in entries], [
			("Finished Goods", -85, 0), ("Processing Accrual", 0, -25), ("Supplied Inventory 1", 0, -60),
		])

	def test_only_the_material_share_is_removed_when_other_costs_or_losses_exist(self):
		entries = self.calculate(stock=90, amount=95)
		self.assertEqual([(row.account, row.debit, row.credit) for row in entries], [
			("Finished Goods", 90, 0), ("Manufacturing Expense", 0, 5), ("Processing Accrual", 0, 25),
			("Valuation Adjustment", 0, 5), ("Manufacturing Expense", 5, 0), ("Supplied Inventory 1", 0, 60),
		])

	def test_legacy_receipt_retains_native_posting(self):
		entries = self.calculate(policy=0)
		self.assertEqual([(row.account, row.debit, row.credit) for row in entries], [
			("Finished Goods", 85, 0), ("Manufacturing Expense", 0, 60), ("Processing Accrual", 0, 25),
			("Supplied Inventory 1", 0, 60), ("Raw Expense 1", 60, 0),
		])

	def test_before_submit_saves_policy_and_return_inherits_it(self):
		doc = Mock(doctype="Subcontracting Receipt", is_return=0, return_against=None,
			company="Company", posting_date=date(2026, 2, 1))
		settings = SimpleNamespace(activation_date=date(2026, 1, 1))
		db = SimpleNamespace(get_value=Mock(return_value=0))
		with patch.object(posting, "get_company_settings", return_value=settings), patch.object(
			posting, "frappe", SimpleNamespace(db=db)
		):
			posting.set_transfer_policy(doc)
			doc.set.assert_called_once_with(posting.POLICY_FIELD, 1)
			doc.set.reset_mock()
			doc.is_return = 1
			doc.return_against = "LEGACY-RECEIPT"
			posting.set_transfer_policy(doc)
			doc.set.assert_called_once_with(posting.POLICY_FIELD, 0)
			db.get_value.assert_called_once_with(doc.doctype, doc.return_against, posting.POLICY_FIELD)
