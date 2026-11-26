"""Permission-aware, read-only Chinese general and subsidiary accounting books."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.desk.query_report import get_report_doc
from frappe.utils import cint, getdate, get_first_day, get_last_day

from china_finance.services.accounting_book_rows import (
	amount, build_book_rows, months, normalize_journal_presentation,
)
from china_finance.services.voucher import deduplicate_accounting_remarks


REPORTS = {"general": "China General Ledger", "detail": "China Subsidiary Ledger"}
MAX_ENTRIES = 100000
MAX_ACCOUNTS = 10000
MAX_SELECTED = 100
ROW_LABELS = {
	"year_opening": "Year opening balance", "opening": "Opening balance",
	"opening_adjustment": "Opening balance adjustment (excluded from turnover)",
	"month_total": "Monthly total", "ytd": "Year-to-date total",
	"ytd_since_activation": "Year-to-date total (history may be incomplete)",
}
GL_FIELDS = [
	"name", "account", "posting_date", "transaction_date", "creation", "voucher_type", "voucher_no", "voucher_detail_no",
	"debit", "credit", "debit_in_account_currency", "credit_in_account_currency", "account_currency",
	"party_type", "party", "cost_center", "project", "is_opening", "remarks",
]


def bounded_list(doctype, *, limit=MAX_ENTRIES, **kwargs):
	rows = frappe.get_list(doctype, limit_page_length=limit + 1, **kwargs)
	if len(rows) > limit:
		frappe.throw(_("Too many accounting book records. Narrow the period or account selection."))
	return rows


def parse_filters(filters):
	filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
	if not isinstance(filters, dict):
		frappe.throw(_("Invalid accounting book filters"))
	f = frappe._dict(filters.copy())
	if not all(f.get(key) for key in ("company", "from_date", "to_date")):
		frappe.throw(_("Please select a company and date range"))
	frappe.has_permission("GL Entry", "read", throw=True)
	frappe.has_permission("Account", "read", throw=True)
	if not frappe.get_list("Company", filters={"name": f.company}, limit_page_length=1):
		frappe.throw(_("Not permitted for this company"), frappe.PermissionError)
	f.from_date, f.to_date = getdate(f.from_date), getdate(f.to_date)
	if f.from_date > f.to_date:
		frappe.throw(_("From Date must be before To Date"))
	if f.from_date != get_first_day(f.from_date) or f.to_date != get_last_day(f.to_date):
		frappe.throw(_("Accounting books require complete months. Select the first and last day of the period."))
	if len(list(months(f.from_date, f.to_date))) > 24:
		frappe.throw(_("Select at most 24 months for an accounting book query."))
	accounts = f.get("account") or []
	if isinstance(accounts, str):
		accounts = frappe.parse_json(accounts) if accounts.startswith("[") else [accounts]
	if not isinstance(accounts, list) or any(not isinstance(name, str) for name in accounts):
		frappe.throw(_("Invalid accounting book filters"))
	f.account = list(dict.fromkeys(accounts))
	if len(f.account) > MAX_SELECTED:
		frappe.throw(_("Select at most {0} accounts.").format(MAX_SELECTED))
	if f.get("party") and not f.get("party_type"):
		frappe.throw(_("Please select Party Type"))
	if f.get("party_type") and f.party_type not in ("Customer", "Supplier", "Employee", "Shareholder"):
		frappe.throw(_("Invalid Party Type"))
	for field, doctype in (("cost_center", "Cost Center"), ("project", "Project"), ("finance_book", "Finance Book"), ("party", f.get("party_type"))):
		if f.get(field):
			conditions = {"name": f[field]}
			if field in ("cost_center", "project"):
				conditions["company"] = f.company
			if not frappe.get_list(doctype, filters=conditions, limit_page_length=1):
				frappe.throw(_("The selected {0} is not available for this query.").format(_(doctype)), frappe.PermissionError)
	return f


def get_accounts(company):
	accounts = bounded_list("Account", limit=MAX_ACCOUNTS, filters={"company": company}, fields=[
		"name", "account_number", "account_name", "parent_account", "is_group", "lft", "rgt",
		"root_type", "account_type", "balance_must_be",
	], order_by="lft, name")
	by_name = {row.name: row for row in accounts}
	for row in accounts:
		parent = by_name.get(row.parent_account)
		# ERPNext may insert several unnumbered categories (Assets / Current
		# Assets) above 1002. Count numbered ancestors, not tree depth.
		row["book_depth"] = (parent.book_depth if parent else 0) + bool(row.account_number)
		row["level"] = row.book_depth if row.account_number else (row.book_depth + 1 if not row.is_group else 0)
	return accounts


def select_accounts(accounts, filters, detail):
	by_name = {row.name: row for row in accounts}
	if any(name not in by_name for name in filters.account):
		frappe.throw(_("The selected account does not belong to the company or is not accessible."), frappe.PermissionError)
	selected = [by_name[name] for name in filters.account]
	if detail:
		display = selected
	elif selected:
		display = [row for row in accounts if row in selected or (cint(filters.get("include_children")) and any(
			parent.lft < row.lft < parent.rgt for parent in selected
		))]
	else:
		level = cint(filters.get("account_level", 1))
		display = [row for row in accounts if row.level and (not level or row.level <= level)]
	for row in display:
		row["ledger_accounts"] = [child.name for child in accounts if row.lft <= child.lft <= row.rgt]
		row["show_zero"] = cint(filters.get("show_zero_values")) or row in selected
	return sorted(display, key=lambda row: (not bool(row.account_number), row.account_number or "", row.name))


def gl_filters(filters, account_names):
	conditions = {"company": filters.company, "is_cancelled": 0, "docstatus": 1, "account": ["in", account_names]}
	for key in ("party_type", "party", "project"):
		if filters.get(key):
			conditions[key] = filters[key]
	if filters.get("cost_center"):
		center = frappe.get_cached_doc("Cost Center", filters.cost_center)
		centers = bounded_list("Cost Center", limit=MAX_ACCOUNTS, filters={
			"company": filters.company, "lft": [">=", center.lft], "rgt": ["<=", center.rgt],
		}, pluck="name")
		conditions["cost_center"] = ["in", centers]
	book = filters.get("finance_book") or frappe.get_cached_value("Company", filters.company, "default_finance_book")
	# Unspecified GL books also participate in each book, as in native GL.
	book_filter = [["finance_book", "is", "not set"]]
	if book:
		book_filter.append(["finance_book", "=", book])
	return conditions, book_filter


def enrich_entries(entries, company, *, detail):
	by_source = defaultdict(list)
	for row in entries:
		by_source[row.voucher_type, row.voucher_no].append(row)
	by_type = defaultdict(list)
	for doctype, name in by_source:
		by_type[doctype].append(name)
	for doctype, names in by_type.items():
		if not frappe.has_permission(doctype, "read"):
			continue
		for offset in range(0, len(names), 300):
			batch = names[offset:offset + 300]
			allowed = bounded_list(doctype, filters={"name": ["in", batch], "company": company, "docstatus": 1}, pluck="name")
			for name in allowed:
				for row in by_source[doctype, name]:
					row["can_open"] = True
			if doctype == "Journal Entry" and allowed:
				# Child rows are read only after authorizing every parent above.
				children = frappe.get_all("Journal Entry Account", filters={"parent": ["in", allowed], "parenttype": doctype}, fields=[
					"name", "parent", "account", "account_currency", "party_type", "party", "cost_center", "project",
					"debit", "credit", "debit_in_account_currency", "credit_in_account_currency", "user_remark",
				], limit_page_length=MAX_ENTRIES + 1)
				if len(children) > MAX_ENTRIES:
					frappe.throw(_("Too many accounting book records. Narrow the period or account selection."))
				child_map = defaultdict(list)
				for row in children:
					child_map[row.parent].append(row)
				for name in allowed:
					normalize_journal_presentation(by_source[doctype, name], child_map[name])
			if detail and allowed and frappe.has_permission("China Accounting Voucher", "read"):
				snapshots = bounded_list("China Accounting Voucher", filters={
					"company": company, "source_doctype": doctype, "source_name": ["in", allowed],
					"docstatus": 1, "source_event": "Posting", "status": "Posted",
				}, fields=["source_name", "statutory_number", "voucher_word", "sequence_number"])
				numbers = defaultdict(list)
				for snapshot in snapshots:
					numbers[snapshot.source_name].append(snapshot)
				for name, values in numbers.items():
					if len(values) == 1 and values[0].statutory_number:
						for row in by_source[doctype, name]:
							row["voucher_number"] = values[0].statutory_number
							row["voucher_word"] = values[0].voucher_word
							row["voucher_sequence_number"] = values[0].sequence_number
			if detail and allowed:
				# Derive counterparts from all visible lines of the voucher, not the
				# selected account slice or the unchecked, free-text GL.against value.
				other = bounded_list("GL Entry", filters={
					"company": company, "is_cancelled": 0, "docstatus": 1,
					"voucher_type": doctype, "voucher_no": ["in", allowed],
				}, fields=["voucher_no", "account", "debit", "credit"])
				counterparts = defaultdict(list)
				for row in other:
					counterparts[row.voucher_no].append(row)
				for name in allowed:
					for row in by_source[doctype, name]:
						net = amount(row.debit) - amount(row.credit)
						row["counterpart_accounts"] = sorted({other.account for other in counterparts[name]
							if net * (amount(other.debit) - amount(other.credit)) < 0})
	return entries


def get_book(filters, book_type="general"):
	if book_type not in REPORTS:
		frappe.throw(_("Invalid accounting book type"))
	get_report_doc(REPORTS[book_type])
	f = parse_filters(filters)
	detail = book_type == "detail"
	accounts = get_accounts(f.company)
	display = select_accounts(accounts, f, detail)
	currency = frappe.get_cached_value("Company", f.company, "default_currency")
	warnings = [_('Only valid posted entries are included. Balances follow your permissions and selected filters; closing entries are included.')]
	scope = []
	for key, label in (("party_type", "Party Type"), ("party", "Party"), ("cost_center", "Cost Center"), ("project", "Project")):
		if f.get(key):
			scope.append(f"{_(label)}: {f[key]}")
	book_name = f.get("finance_book") or frappe.get_cached_value("Company", f.company, "default_finance_book")
	scope.append(f'{_("Finance Book")}: {book_name or _("Default finance book")} ({_("Includes entries without a finance book")})')
	warnings.append(_("Selected scope: {0}").format("; ".join(scope)))
	if not display:
		return {"filters": f, "currency": currency, "rows": [], "warnings": [_('Select one or more accounts to view the subsidiary ledger.')], "book_type": book_type}
	from erpnext.accounts.utils import get_fiscal_year
	fiscal_starts = {}
	for month, month_end in months(f.from_date, f.to_date):
		fy = get_fiscal_year(month, company=f.company, as_dict=True)
		if getdate(fy.year_start_date).day != 1 or getdate(fy.year_end_date) < month_end:
			frappe.throw(_("Accounting books require fiscal years aligned to complete months."))
		fiscal_starts[month] = getdate(fy.year_start_date)
	earliest = min(fiscal_starts.values())
	names = sorted({name for account in display for name in account.ledger_accounts})
	conditions, book_filter = gl_filters(f, names)
	opening_rows = bounded_list("GL Entry", limit=MAX_ACCOUNTS, filters={**conditions, "posting_date": ["<", earliest]},
		or_filters=book_filter, fields=["account", {"SUM": "debit", "as": "debit"}, {"SUM": "credit", "as": "credit"}], group_by="account", order_by="account")
	opening = {row.account: amount(row.debit) - amount(row.credit) for row in opening_rows}
	entries = bounded_list("GL Entry", filters={**conditions, "posting_date": ["between", [earliest, f.to_date]]},
		or_filters=book_filter, fields=GL_FIELDS, order_by="posting_date, creation, name")
	enrich_entries(entries, f.company, detail=detail)
	account_labels = {row.name: " - ".join(filter(None, (row.account_number, row.account_name))) for row in accounts}
	for row in entries:
		row["remarks"] = deduplicate_accounting_remarks(row.remarks)
		row["business_date"] = row.get("transaction_date")
		row["against"] = "; ".join(account_labels[name] for name in row.get("counterpart_accounts", []) if name in account_labels)
		row["number_pending"] = not bool(row.get("voucher_number"))
		row["voucher_number"] = row.get("voucher_number") or row.voucher_no
	activation = frappe.db.get_value("China Finance Settings", {"company": f.company}, "activation_date")
	if activation and earliest < getdate(activation):
		warnings.append(_("Company activation is {0}. Earlier history may be incomplete; year-to-date totals include only entries recorded in this system.").format(activation))
	try:
		rows = build_book_rows(display, entries, opening, f.from_date, f.to_date, fiscal_starts,
			detail=detail, activation_date=activation, max_rows=MAX_ENTRIES)
	except OverflowError:
		frappe.throw(_("Too many accounting book records. Narrow the period or account selection."))
	for row in rows:
		row["currency"] = currency
		row["summary"] = _(ROW_LABELS[row["row_kind"]]) if row["row_kind"] != "transaction" else row["remarks"]
		row["balance_direction"] = _({"debit": "借", "credit": "贷", "flat": "平"}[row["balance_direction"]])
	return {"filters": f, "currency": currency, "rows": rows, "warnings": warnings, "book_type": book_type}


def get_columns(detail=False):
	def col(name, label, width=120, fieldtype="Data"):
		return {"fieldname": name, "label": _(label), "fieldtype": fieldtype, "width": width}
	columns = [col("account_number", "Account Code", 90), col("account_name", "Account Name", 180)]
	if detail:
		columns += [col("posting_date", "Date", 120, "Date"), col("business_date", "Business Date", 120, "Date"), col("voucher_number", "Ledger Voucher No.", 130)]
	else:
		columns += [col("period", "Period", 90)]
	columns += [col("summary", "摘要", 220 if detail else 200)]
	if detail:
		columns += [col("against", "Counterpart Accounts", 200)]
	columns += [col(name, label, width, "Float" if name != "balance_direction" else "Data") for name, label, width in (
		("debit", "Debit", 120), ("credit", "Credit", 120), ("balance_direction", "Direction", 60), ("balance", "Balance", 130),
	)]
	for column in columns:
		if column["fieldtype"] == "Float":
			column["precision"] = 2
	return columns


def execute_book(filters, book_type):
	book = get_book(filters, book_type)
	columns = get_columns(book_type == "detail")
	if book_type == "detail" and len(book["filters"].account) == 1:
		columns = [column for column in columns if column["fieldname"] not in ("account_number", "account_name")]
		if book["rows"]:
			first = book["rows"][0]
			book["warnings"].insert(0, f'{_("Account")}: {first["account_number"]} - {first["account_name"]}')
	message = "<br>".join(frappe.utils.escape_html(value) for value in [
		_("Currency: {0}").format(book["currency"]), *book["warnings"],
	])
	# No grand total: account parents, monthly and YTD rows overlap by design.
	return columns, book["rows"], message, None, None, True


@frappe.whitelist()
def adjacent_account(company, account=None, direction=1):
	get_report_doc(REPORTS["detail"])
	if not frappe.get_list("Company", filters={"name": company}, limit_page_length=1):
		frappe.throw(_("Not permitted for this company"), frappe.PermissionError)
	accounts = [row.name for row in get_accounts(company) if not row.is_group]
	if not accounts:
		return None
	if not account:
		return accounts[0]
	if account not in accounts:
		frappe.throw(_("Select one leaf account to use previous or next account."))
	index = accounts.index(account) + (1 if cint(direction) > 0 else -1)
	return accounts[index] if 0 <= index < len(accounts) else None
