"""Read-only, complete-voucher printing from the voucher ledger."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.desk.query_report import get_report_doc
from frappe.model.meta import get_field_precision
from frappe.utils import fmt_money, formatdate, getdate, money_in_words

from china_finance.china_finance.report.china_voucher_ledger.china_voucher_ledger import execute

DETAIL_FILTERS = ("account", "party_type", "party", "search_text")


@frappe.whitelist()
def get_voucher_print_data(filters, voucher_keys):
	"""Recheck report/source permissions; never accept amounts from the browser."""
	filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
	voucher_keys = frappe.parse_json(voucher_keys) if isinstance(voucher_keys, str) else voucher_keys
	if not isinstance(filters, dict) or not isinstance(voucher_keys, list):
		frappe.throw(_("Invalid print parameters"))
	if not all(isinstance(key, str) and key for key in voucher_keys):
		frappe.throw(_("Invalid print parameters"))
	if not all(filters.get(field) for field in ("company", "from_date", "to_date")):
		frappe.throw(_("Please select a company and date range before printing"))
	if getdate(filters["from_date"]) > getdate(filters["to_date"]):
		frappe.throw(_("From Date must be before To Date"))
	get_report_doc("China Voucher Ledger")
	frappe.has_permission("Journal Entry", "print", throw=True)
	keys = list(dict.fromkeys(voucher_keys))
	key_set = set(keys)
	if not keys:
		frappe.throw(_("No vouchers to print"))

	# execute mutates filters, so each query gets its own copy. Its existing
	# company, snapshot, source and GL permission checks remain authoritative.
	matched_rows = execute(frappe._dict(filters.copy()))[1]
	matched = {row["voucher_snapshot"] for row in matched_rows}
	if not key_set.issubset(matched):
		frappe.throw(_("Voucher results have changed. Refresh the report before printing."))
	rows = matched_rows
	if any(filters.get(field) for field in DETAIL_FILTERS):
		complete_filters = {key: value for key, value in filters.items() if key not in DETAIL_FILTERS}
		rows = execute(frappe._dict(complete_filters))[1]
	groups = defaultdict(list)
	for row in rows:
		if row["voucher_snapshot"] in key_set:
			groups[row["voucher_snapshot"]].append(frappe._dict(row))
	if set(groups) != key_set:
		frappe.throw(_("Voucher results have changed. Refresh the report before printing."))

	first_rows = [groups[key][0] for key in keys]
	for row in first_rows:
		frappe.has_permission(row.source_doctype, "print", row.source_name, throw=True)
	_validate_pending_voucher_completeness(groups, filters["company"])
	metadata = _get_metadata(first_rows, filters["company"])
	return [_format_voucher(groups[key], metadata.get(key, {}), filters["company"]) for key in keys]


def _validate_pending_voucher_completeness(groups, company):
	"""Fail closed if GL permissions hide any part of a pending voucher."""
	by_source = defaultdict(list)
	for rows in groups.values():
		if rows[0].snapshot_pending:
			by_source[rows[0].source_doctype].append(rows)
	for doctype, voucher_groups in by_source.items():
		# Count all active entries only for already-authorized source documents.
		# Do not retrieve hidden GL names, accounts or amounts, or return counts.
		# A balanced visible subset is not sufficient evidence of completeness.
		counts = {
			row.voucher_no: int(row.entry_count)
			for row in frappe.get_all(
				"GL Entry",
				filters={
					"company": company,
					"voucher_type": doctype,
					"voucher_no": ["in", [rows[0].source_name for rows in voucher_groups]],
					"is_cancelled": 0,
				},
				fields=["voucher_no", {"COUNT": "name", "as": "entry_count"}],
				group_by="voucher_no",
			)
		}
		for rows in voucher_groups:
			gl_entries = {row.get("gl_entry") for row in rows}
			expected = counts.get(rows[0].source_name, 0)
			if (
				not expected or None in gl_entries or "" in gl_entries
				or len(gl_entries) != len(rows) or len(rows) != expected
			):
				frappe.throw(_(
					"Voucher {0} has incomplete ledger entries for printing. Check read permissions or complete its accounting snapshot, then refresh the report."
				).format(rows[0].source_name))


def _get_metadata(first_rows, company):
	"""Bulk reads are restricted to identities already authorized by execute."""
	snapshot_names = [row.voucher_snapshot for row in first_rows if not row.draft_name and not row.snapshot_pending]
	metadata = {}
	if snapshot_names:
		for doc in frappe.get_all(
			"China Accounting Voucher",
			filters={"name": ["in", snapshot_names], "company": company, "docstatus": 1},
			fields=["name", "prepared_by", "reviewed_by", "posted_by", "attachment_count"],
		):
			metadata[doc.name] = dict(doc)
	# Drafts and pending snapshots have no certified reviewer/poster metadata.
	by_source = defaultdict(list)
	for row in first_rows:
		if row.voucher_snapshot not in metadata:
			by_source[row.source_doctype].append(row)
	for doctype, source_rows in by_source.items():
		owners = dict(frappe.get_all(
			doctype, filters={"name": ["in", [row.source_name for row in source_rows]], "company": company},
			fields=["name", "owner"], as_list=True,
		))
		for row in source_rows:
			metadata[row.voucher_snapshot] = {"prepared_by": owners.get(row.source_name, "")}
	users = {
		doc.get(field) for doc in metadata.values()
		for field in ("prepared_by", "reviewed_by", "posted_by") if doc.get(field)
	}
	names = dict(frappe.get_all("User", filters={"name": ["in", list(users)]}, fields=["name", "full_name"], as_list=True)) if users else {}
	for doc in metadata.values():
		for field in ("prepared_by", "reviewed_by", "posted_by"):
			user = doc.get(field)
			doc[field] = names.get(user) or user or ""
	return metadata


def _format_voucher(rows, metadata, company):
	first = rows[0]
	currency = first.currency
	precision = get_field_precision(frappe._dict(fieldtype="Currency"), currency=currency)
	unit = Decimal(1).scaleb(-precision)

	def amount(value):
		return Decimal(str(value or 0)).quantize(unit, rounding=ROUND_HALF_UP)

	total_debit = sum((amount(row.debit) for row in rows), Decimal(0))
	total_credit = sum((amount(row.credit) for row in rows), Decimal(0))
	status = ""
	if first.snapshot_pending:
		status = _("已记账，待补齐")
	elif first.voucher_status != 1:
		status = {0: _("未记账"), 3: _("待记账"), 2: _("已冲销")}.get(first.voucher_status, "")
	return {
		"key": first.voucher_snapshot,
		"company": company,
		"currency": currency,
		"date": formatdate(first.posting_date),
		"number": first.statutory_number or first.source_name,
		"status": status,
		"prepared_by": metadata.get("prepared_by", ""),
		"reviewed_by": metadata.get("reviewed_by", ""),
		"posted_by": metadata.get("posted_by", ""),
		"attachment_count": metadata.get("attachment_count"),
		"total_debit": fmt_money(total_debit, precision=precision),
		"total_credit": fmt_money(total_credit, precision=precision),
		"amount_in_words": amount_in_words(total_debit, currency, precision),
		"entries": [{
			"summary": row.remarks or "",
			"account": row.account_label or row.account or "",
			"debit": fmt_money(amount(row.debit), precision=precision) if amount(row.debit) else "",
			"credit": fmt_money(amount(row.credit), precision=precision) if amount(row.credit) else "",
		} for row in rows],
	}


def amount_in_words(value, currency, precision=2):
	if currency == "CNY" and precision == 2 and (frappe.local.lang or "").startswith("zh"):
		return chinese_money_in_words(value)
	text = money_in_words(abs(value), currency)
	return _("Negative {0}").format(text) if value < 0 else text


def chinese_money_in_words(value):
	"""Financial uppercase CNY, rounded once using decimal arithmetic."""
	value = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
	negative = value < 0
	value = abs(value)
	integer = int(value)
	fraction = int((value - integer) * 100)
	digits = "零壹贰叁肆伍陆柒捌玖"
	groups = []
	while integer:
		groups.append(integer % 10000)
		integer //= 10000
	group_units = ("", "万", "亿", "兆", "京")
	if len(groups) > len(group_units):
		frappe.throw(_("Amount is too large to print in words"))
	text = ""
	zero = False
	for index in range(len(groups) - 1, -1, -1):
		group = groups[index]
		if not group:
			zero = bool(text)
			continue
		if text and (zero or group < 1000):
			text += digits[0]
		zero = False
		part = ""
		inner_zero = False
		for position in range(3, -1, -1):
			digit = group // (10 ** position) % 10
			if digit:
				if inner_zero:
					part += digits[0]
				part += digits[digit] + ("", "拾", "佰", "仟")[position]
				inner_zero = False
			elif part:
				inner_zero = True
		text += part + group_units[index]
	text = (text or digits[0]) + "元"
	jiao, fen = divmod(fraction, 10)
	if jiao:
		text += digits[jiao] + "角"
	elif fen:
		text += digits[0]
	text += digits[fen] + "分" if fen else "整"
	return ("负" if negative else "") + text
