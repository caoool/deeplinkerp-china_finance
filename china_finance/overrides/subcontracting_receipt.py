import frappe
from frappe.utils import flt

from china_finance.services.voucher import get_company_settings, replace_reposted_subcontracting_snapshot


class DirectSubcontractingMaterialTransfer:
	"""Keep the native inventory and service legs without an expense bridge."""

	def get_gl_entries(self, inventory_account_map=None):
		self.flags.china_direct_subcontracting_transfer = False
		return super().get_gl_entries(inventory_account_map)

	def make_gl_entries(self, gl_entries=None, from_repost=False, via_landed_cost_voucher=False):
		super().make_gl_entries(gl_entries, from_repost, via_landed_cost_voucher)
		if from_repost and self.flags.china_direct_subcontracting_transfer:
			replace_reposted_subcontracting_snapshot(self)

	def _make_supplied_items_gl_entries(
		self, gl_entries, item, supplied_items, inventory_account_map, remarks,
	):
		material_start = len(gl_entries)
		super()._make_supplied_items_gl_entries(gl_entries, item, supplied_items, inventory_account_map, remarks)
		if not supplied_items or not flt(item.rate) or not flt(item.qty) or not get_company_settings(self.company):
			return

		material_entries = gl_entries[material_start:]
		amounts = [flt(row.amount) for row in supplied_items if flt(row.amount)]
		warehouse_entries = material_entries[::2]
		expense_entries = material_entries[1::2]
		if not amounts or len(material_entries) != 2 * len(amounts) or any(
			not warehouse.account or not expense.account
			or not _is_posting(warehouse, 0, amount)
			or not _is_posting(expense, amount, 0)
			or warehouse.against != expense.account or expense.against != warehouse.account
			for warehouse, expense, amount in zip(warehouse_entries, expense_entries, amounts)
		):
			return

		inventory = self.get_inventory_account_dict(item, inventory_account_map)
		if not inventory.get("account"):
			return
		stock_value = flt(frappe.db.get_value("Stock Ledger Entry", {
			"voucher_type": self.doctype,
			"voucher_no": self.name,
			"voucher_detail_no": item.name,
			"warehouse": item.warehouse,
			"is_cancelled": 0,
		}, "stock_value_difference"))
		precision = item.precision("amount")
		loss = flt(flt(item.amount) - stock_value, precision)
		# ERPNext emits three finished-item entries followed by two optional
		# valuation-loss entries. Both loss entries stay in the native map.
		offset = 5 if loss else 3
		if material_start < offset:
			return
		start = material_start - offset
		stock, bridge, service = gl_entries[start:start + 3]
		loss_entries = gl_entries[start + 3:material_start]
		if not (
			stock.account == inventory["account"]
			and stock.against == item.expense_account
			and _is_posting(stock, stock_value, 0)
			and bridge.account == item.expense_account
			and bridge.against == stock.account
			and service.account == (item.service_expense_account or item.expense_account)
			and service.against == stock.account
			and _is_posting(bridge, 0, stock_value - flt(service.credit))
			and _is_posting(service, 0, flt(service.credit))
		):
			return
		if loss:
			loss_credit, loss_debit = loss_entries
			loss_account = self.get_company_default("stock_adjustment_account", ignore_validation=True)
			if not (
				loss_credit.account == loss_account
				and loss_credit.against == bridge.account
				and _is_posting(loss_credit, 0, loss)
				and loss_debit.account == bridge.account
				and loss_debit.against == loss_account
				and _is_posting(loss_debit, loss, 0)
			):
				return

		remainder = flt(bridge.credit) - sum(amounts)
		replacement = []
		if abs(remainder) >= 1e-9:
			self.add_gl_entry(
				gl_entries=replacement,
				account=bridge.account, cost_center=item.cost_center,
				debit=0, credit=remainder, remarks=remarks,
				against_account=stock.account, account_currency=bridge.account_currency,
				project=item.project, item=item,
			)
		for warehouse in warehouse_entries:
			warehouse.against = stock.account
		stock.against = ", ".join(dict.fromkeys(
			entry.account for entry in [*warehouse_entries, *replacement, service] if flt(entry.credit)
		))
		gl_entries[start:] = [stock, *replacement, service, *loss_entries, *warehouse_entries]
		self.flags.china_direct_subcontracting_transfer = True


def _is_posting(entry, debit, credit):
	return abs(flt(entry.debit) - debit) < 1e-9 and abs(flt(entry.credit) - credit) < 1e-9
