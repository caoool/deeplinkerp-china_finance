"""Full-scope, authorized accounting-book Excel and printable HTML."""

import re
from io import BytesIO

import frappe
from frappe import _
from frappe.utils import formatdate, fmt_money

from china_finance.services.accounting_books import get_book


def sections(book):
	result = []
	for row in book["rows"]:
		if not result or result[-1]["account"] != row["account"]:
			result.append({"account": row["account"], "number": row["account_number"], "label": row["account_name"], "rows": []})
		result[-1]["rows"].append(row)
	return result


def output_columns(detail):
	if detail:
		return [
			("posting_date", _("Date"), 18), ("business_date", _("Business Date"), 18),
			("voucher_number", _("Ledger Voucher No."), 22), ("summary", _("摘要"), 42),
			("against", _("Counterpart Accounts"), 32),
			("debit", _("Debit"), 18), ("credit", _("Credit"), 18),
			("balance_direction", _("Direction"), 10), ("balance", _("Amount"), 20),
		]
	return [
		("account_number", _("Account Code"), 14), ("account_name", _("Account Name"), 30),
		("period", _("Period"), 13), ("summary", _("摘要"), 46),
		("debit", _("Debit"), 18), ("credit", _("Credit"), 18),
		("balance_direction", _("Direction"), 10), ("balance", _("Amount"), 20),
	]


def make_xlsx(book):
	import xlsxwriter

	stream = BytesIO()
	workbook = xlsxwriter.Workbook(stream, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
	detail = book["book_type"] == "detail"
	columns = output_columns(detail)
	title = _("China Subsidiary Ledger" if detail else "China General Ledger")
	base = {"font_name": "Arial", "font_size": 10, "valign": "vcenter", "border": 1, "text_wrap": True}
	text_format = workbook.add_format(base)
	bold = workbook.add_format({**base, "bold": True, "bg_color": "#EDF3FA"})
	header = workbook.add_format({**base, "bold": True, "align": "center", "bg_color": "#EDF3FA"})
	title_format = workbook.add_format({"bold": True, "font_size": 18, "align": "center"})
	meta = workbook.add_format({"font_size": 10, "text_wrap": True})
	formats = {key: workbook.add_format({**base, "num_format": "#,##0.00;[Red]-#,##0.00;;", **extra}) for key, extra in (
		("normal", {}), ("total", {"bold": True, "bg_color": "#EDF3FA"}),
	)}
	last = len(columns) - 1
	# A sheet has one fixed repeat_rows range. Detail accounts therefore get
	# separate sheets so continuation pages repeat the correct account identity.
	parts = (sections(book) or [None]) if detail else [None]
	for part_index, section in enumerate(parts):
		if section:
			label = f'{part_index + 1:02d} {section["number"]} {section["label"]}'
			sheet_name = re.sub(r"[\[\]:*?/\\\x00-\x1f]", " ", label)[:31].rstrip("'")
		else:
			sheet_name = title[:31]
		sheet = workbook.add_worksheet(sheet_name)
		sheet.merge_range(0, 0, 0, last, title, title_format)
		sheet.merge_range(1, 0, 1, last, f'{book["filters"].company}    {book["filters"].from_date} — {book["filters"].to_date}    {book["currency"]}', meta)
		sheet.merge_range(2, 0, 2, last, "\n".join(book["warnings"]), meta)
		sheet.set_row(2, 40 if len(book["warnings"]) > 1 else 28)
		header_start = 3
		if section:
			sheet.merge_range(3, 0, 3, last, f'{_("Account")}: {section["number"]} - {section["label"]}', bold)
			sheet.set_row(3, 28)
			header_start = 4
		for index, (_key, label, width) in enumerate(columns):
			sheet.set_column(index, index, width)
			if index < last - 1:
				sheet.merge_range(header_start, index, header_start + 1, index, label, header)
			else:
				sheet.write_string(header_start + 1, index, label, header)
		sheet.merge_range(header_start, last - 1, header_start, last, _("Balance"), header)
		line = header_start + 2
		sheet.freeze_panes(line, 2)
		sheet.repeat_rows(0, line - 1)
		for row in section["rows"] if section else book["rows"]:
			is_total = row["row_kind"] != "transaction"
			for index, (key, _label, _width) in enumerate(columns):
				value = row.get(key)
				if key in ("debit", "credit", "balance") and value is not None:
					sheet.write_number(line, index, float(value), formats["total" if is_total else "normal"])
				else:
					sheet.write_string(line, index, str(value or ""), bold if is_total else text_format)
			line += 1
		sheet.set_landscape()
		sheet.set_paper(9)
		sheet.fit_to_pages(1, 0)
		sheet.set_margins(0.3, 0.3, 0.4, 0.4)
		sheet.set_footer("&C&P / &N")
		sheet.print_area(0, 0, max(header_start + 1, line - 1), last)
	workbook.close()
	return stream.getvalue()


@frappe.whitelist()
def export_book(filters, book_type="general"):
	frappe.has_permission("GL Entry", "export", throw=True)
	book = get_book(filters, book_type)
	title = _("China Subsidiary Ledger" if book_type == "detail" else "China General Ledger")
	# The browser supplies filters only. It cannot inject rows or amounts.
	frappe.local.response.filename = f'{book["filters"].company}-{title}-{book["filters"].from_date}-{book["filters"].to_date}.xlsx'
	frappe.local.response.filecontent = make_xlsx(book)
	frappe.local.response.type = "binary"


@frappe.whitelist()
def print_book(filters, book_type="general"):
	frappe.has_permission("GL Entry", "print", throw=True)
	book = get_book(filters, book_type)
	columns = output_columns(book_type == "detail")
	return frappe.render_template("templates/accounting_book.html", {
		"book": book, "sections": sections(book), "columns": columns,
		"total_width": sum(width for _key, _label, width in columns),
		"title": _("China Subsidiary Ledger" if book_type == "detail" else "China General Ledger"),
		"format_date": formatdate, "format_amount": lambda value: fmt_money(value, precision=2) if value else "",
	})
