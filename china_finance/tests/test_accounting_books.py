"""Read-only book invariants; no accounting documents are posted by these tests."""

import unittest
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import frappe

from china_finance.services.accounting_book_rows import build_book_rows, months, normalize_journal_presentation
from china_finance.services import accounting_books as service
from china_finance.services.accounting_book_output import make_xlsx, output_columns, sections


def account(name="bank", **values):
	return {"name": name, "account_number": "1002", "account_name": "Bank", "root_type": "Asset", "ledger_accounts": [name], **values}


def entry(day, debit=0, credit=0, **values):
	return {"account": "bank", "posting_date": day, "debit": debit, "credit": credit, **values}


def books(entries, *, start="2026-01-01", end="2026-03-31", opening=None, accounts=None, **kwargs):
	fiscal = {month: date(month.year, 1, 1) for month, _ in months(start, end)}
	return build_book_rows(accounts or [account()], entries, opening or {}, start, end, fiscal, **kwargs)


class BookCalculationsTest(unittest.TestCase):
	def test_formal_numbers_sort_numerically_across_source_types_before_running_balance(self):
		entries = [entry("2026-01-02", credit=20, voucher_type="Journal Entry", voucher_no="JE-1",
			voucher_number="记2", voucher_word="记", voucher_sequence_number=2),
			entry("2026-01-02", 10, voucher_type="Journal Entry", voucher_no="JE-0",
				voucher_number="记10", voucher_word="记", voucher_sequence_number=10),
			entry("2026-01-02", 100, voucher_type="Payment Entry", voucher_no="PAY-1",
				voucher_number="记1", voucher_word="记", voucher_sequence_number=1)]
		rows = books(entries, detail=True)
		transactions = [r for r in rows if r["row_kind"] == "transaction"]
		self.assertEqual([r["voucher_number"] for r in transactions], ["记1", "记2", "记10"])
		self.assertEqual([r["balance"] for r in transactions], [100, 80, 90])
		self.assertEqual((rows[-1]["debit"], rows[-1]["credit"], rows[-1]["balance"]), (110, 20, 90))

	def test_missing_numbers_use_stable_fallback_without_parsing_source_id(self):
		entries = [entry("2026-01-02", 1, voucher_type="Payment Entry", voucher_no="PAY-2", voucher_number="PAY-2"),
			entry("2026-01-02", 1, voucher_type="Journal Entry", voucher_no="JE-1", voucher_number="JE-1"),
			entry("2026-01-02", 1, voucher_type="Payment Entry", voucher_no="PAY-9", voucher_number="记9", voucher_word="记", voucher_sequence_number=9),
			entry("2026-01-01", 1, voucher_type="Journal Entry", voucher_no="OLD", voucher_number="OLD")]
		rows = books(entries, detail=True)
		self.assertEqual([r["voucher_no"] for r in rows if r["row_kind"] == "transaction"], ["OLD", "PAY-9", "JE-1", "PAY-2"])
		self.assertEqual(rows, books(list(reversed(entries)), detail=True))

	def test_october_opening_month_and_ytd_have_distinct_scopes(self):
		rows = books([entry("2026-01-02", 200), entry("2026-09-01", credit=20), entry("2026-10-03", credit=30)],
			start="2026-10-01", end="2026-10-31", opening={"bank": 10})
		self.assertEqual([(r["row_kind"], r["balance"]) for r in rows], [
			("opening", Decimal(190)), ("month_total", Decimal(160)), ("ytd", Decimal(160))])
		self.assertEqual((rows[1]["debit"], rows[1]["credit"]), (0, 30))
		self.assertEqual((rows[2]["debit"], rows[2]["credit"]), (200, 50))

	def test_initial_and_mid_period_openings_never_inflate_turnover(self):
		entries = [entry("2026-01-01", 100, is_opening="Yes"), entry("2026-02-05", 50, is_opening="Yes"), entry("2026-02-06", credit=20)]
		rows = books(entries, detail=True)
		self.assertEqual(rows[0]["balance"], 100)
		self.assertEqual([r["balance"] for r in rows if r["row_kind"] == "opening_adjustment"], [150])
		self.assertEqual((rows[-1]["debit"], rows[-1]["credit"], rows[-1]["balance"]), (0, 20, 130))
		general = books(entries)
		self.assertEqual([r["balance"] for r in general if r["row_kind"] == "opening_adjustment"], [150])
		self.assertEqual(general[-1]["balance"], rows[-1]["balance"])

	def test_cross_year_turnover_resets_but_balance_rolls_forward(self):
		rows = books([entry("2026-12-05", 100), entry("2027-01-03", credit=40)], start="2026-12-01", end="2027-01-31")
		ytd = [r for r in rows if r["row_kind"] == "ytd"]
		self.assertEqual([(r["debit"], r["credit"], r["balance"]) for r in ytd], [(100, 0, 100), (0, 40, 60)])

	def test_no_movement_account_keeps_balance_and_every_month(self):
		rows = books([], opening={"bank": "12.34"})
		self.assertEqual(len(rows), 7)
		self.assertTrue(all(r["balance"] == Decimal("12.34") for r in rows))

	def test_parent_and_leaf_sections_are_separate_not_a_grand_total(self):
		rows = books([entry("2026-01-02", 10), entry("2026-01-03", 20, account="cash")],
			accounts=[account("parent", ledger_accounts=["bank", "cash"]), account()])
		jan = [r for r in rows if r["row_kind"] == "month_total" and r["period"] == "2026-01"]
		self.assertEqual([r["debit"] for r in jan], [30, 10])
		self.assertFalse(any(r["row_kind"] == "grand_total" for r in rows))

	def test_negative_balance_and_zero_use_normal_direction(self):
		rows = books([entry("2026-01-02", credit=100), entry("2026-01-03", 100)], detail=True)
		transactions = [r for r in rows if r["row_kind"] == "transaction"]
		self.assertEqual((transactions[0]["balance_direction"], transactions[0]["balance"]), ("debit", -100))
		self.assertEqual((transactions[1]["balance_direction"], transactions[1]["balance"]), ("flat", 0))
		rows = books([], opening={"bank": -20}, accounts=[account(account_type="Accumulated Depreciation")])
		self.assertEqual((rows[0]["balance_direction"], rows[0]["balance"]), ("credit", 20))

	def test_opening_and_red_and_closing_share_one_net_balance(self):
		rows = books([entry("2026-01-01", 100, is_opening="Yes"), entry("2026-01-03", "-0.32"),
			entry("2026-01-31", credit="99.68", voucher_type="Period Closing Voucher")], detail=True)
		self.assertEqual(rows[-1]["balance"], 0)
		self.assertEqual(rows[-1]["debit"], Decimal("-0.32"))
		self.assertEqual(rows[-1]["credit"], Decimal("99.68"))

	def test_activation_notice_does_not_invent_missing_turnover(self):
		rows = books([entry("2026-07-02", 20)], start="2026-07-01", end="2026-07-31", activation_date="2026-07-01")
		self.assertEqual(rows[-1]["row_kind"], "ytd_since_activation")
		self.assertEqual(rows[-1]["debit"], 20)

	def test_non_january_fiscal_year(self):
		fiscal = {date(2026, 10, 1): date(2026, 4, 1)}
		rows = build_book_rows([account()], [entry("2026-04-01", 10), entry("2026-10-01", 20)], {},
			"2026-10-01", "2026-10-31", fiscal)
		self.assertEqual(rows[-1]["debit"], 30)

	def test_decimal_and_limit(self):
		rows = books([entry("2026-01-02", "0.1"), entry("2026-01-03", "0.2")])
		self.assertEqual(rows[-1]["balance"], Decimal("0.3"))
		with self.assertRaises(OverflowError):
			books([entry("2026-01-02", 1)], max_rows=2)


class BookSourceMatchingTest(unittest.TestCase):
	@patch.object(frappe, "has_permission", return_value=True)
	def test_formal_sort_metadata_comes_from_authorized_unique_snapshot(self, permission):
		row = frappe._dict(entry("2026-01-02", 10, voucher_type="Payment Entry", voucher_no="PAY-1"))
		snapshot = frappe._dict(source_name="PAY-1", statutory_number="记2", voucher_word="记", sequence_number=2)
		with patch.object(service, "bounded_list", side_effect=[["PAY-1"], [snapshot], []]) as query:
			service.enrich_entries([row], "Company A", detail=True)
		self.assertEqual((row.voucher_word, row.voucher_sequence_number, row.voucher_number), ("记", 2, "记2"))
		self.assertEqual(query.call_args_list[1].kwargs["filters"]["company"], "Company A")
		duplicate = frappe._dict(entry("2026-01-02", 10, voucher_type="Payment Entry", voucher_no="PAY-1"))
		with patch.object(service, "bounded_list", side_effect=[["PAY-1"], [snapshot, snapshot], []]):
			service.enrich_entries([duplicate], "Company A", detail=True)
		self.assertIsNone(duplicate.voucher_sequence_number)

	def test_negative_debit_restored_only_for_complete_group(self):
		gl = [entry("2026-01-02", credit=5, credit_in_account_currency=5, voucher_detail_no="source")]
		source = [{"name": "source", "account": "bank", "debit": -5, "debit_in_account_currency": -5, "user_remark": "Interest"}]
		normalize_journal_presentation(gl, source)
		self.assertEqual((gl[0]["debit"], gl[0]["credit"], gl[0]["remarks"]), (-5, 0, "Interest"))

	def test_merged_group_with_coincidental_amount_is_not_guessed(self):
		gl = [entry("2026-01-02", credit=5, credit_in_account_currency=5, voucher_detail_no="source")]
		source = [{"account": "bank", "debit": v, "debit_in_account_currency": v} for v in (-5, 10, -10)]
		normalize_journal_presentation(gl, source)
		self.assertEqual((gl[0]["debit"], gl[0]["credit"]), (0, 5))

	def test_party_and_cost_center_must_match(self):
		gl = [entry("2026-01-02", credit=5, credit_in_account_currency=5, party="A")]
		source = [{"account": "bank", "debit": -5, "debit_in_account_currency": -5, "party": "B"}]
		normalize_journal_presentation(gl, source)
		self.assertEqual(gl[0]["credit"], 5)


class BookAuthorizationTest(unittest.TestCase):
	def setUp(self):
		self.filters = {"company": "Company A", "from_date": "2026-01-01", "to_date": "2026-01-31"}
		self.throw = patch.object(frappe, "throw", side_effect=lambda msg, exc=frappe.ValidationError: (_ for _ in ()).throw(exc(msg)))
		self.throw.start()
		self.addCleanup(self.throw.stop)
		translation = patch.object(service, "_", side_effect=lambda text: text)
		translation.start()
		self.addCleanup(translation.stop)

	def test_unnumbered_categories_do_not_hide_level_one_accounts(self):
		accounts = [frappe._dict(name=name, parent_account=parent, account_number=number, is_group=group)
			for name, parent, number, group in (("Assets", None, "", 1), ("Current", "Assets", "", 1),
				("Bank", "Current", "1002", 1), ("Deposit", "Bank", "100201", 0))]
		with patch.object(service, "bounded_list", return_value=accounts):
			result = service.get_accounts("Company A")
		self.assertEqual([row.level for row in result], [0, 0, 1, 2])

	@patch.object(frappe, "has_permission")
	@patch.object(frappe, "get_list", return_value=[])
	def test_company_rejected_before_account_or_gl_query(self, get_list, permission):
		with self.assertRaises(frappe.PermissionError):
			service.parse_filters(self.filters)
		self.assertEqual(get_list.call_args.args[0], "Company")
		self.assertEqual(get_list.call_count, 1)

	@patch.object(frappe, "has_permission")
	@patch.object(frappe, "get_list", return_value=[{"name": "Company A"}])
	def test_partial_month_rejected(self, get_list, permission):
		with self.assertRaises(frappe.ValidationError):
			service.parse_filters({**self.filters, "from_date": "2026-01-02"})

	def test_inaccessible_account_cannot_expand_into_other_company(self):
		with self.assertRaises(frappe.PermissionError):
			service.select_accounts([], frappe._dict(account=["Company B Bank"]), True)

	@patch.object(frappe, "get_list", return_value=[{}, {}, {}])
	def test_query_limit_fails_instead_of_partial_totals(self, get_list):
		with self.assertRaises(frappe.ValidationError):
			service.bounded_list("GL Entry", limit=2)


class BookExcelTest(unittest.TestCase):
	def test_numeric_cells_safe_text_and_full_months(self):
		from openpyxl import load_workbook
		rows = books([entry("2026-01-02", credit="12.34", remarks='=HYPERLINK("bad")')], detail=True)
		for row in rows:
			row["summary"] = row.get("remarks") or row["row_kind"]
		book = {"book_type": "detail", "filters": frappe._dict(company="Test", from_date="2026-01-01", to_date="2026-03-31"),
			"currency": "CNY", "warnings": ["Only posted entries"], "rows": rows}
		with patch("china_finance.services.accounting_book_output._", side_effect=lambda text: text):
			content = make_xlsx(book)
		sheet = load_workbook(BytesIO(content)).active
		self.assertEqual(sheet.freeze_panes, "C7")
		self.assertEqual(sheet.print_title_rows, "$1:$6")
		self.assertIn("1002 - Bank", sheet["A4"].value)
		self.assertEqual(sheet["D8"].value, '=HYPERLINK("bad")')
		self.assertEqual(sheet["D8"].data_type, "s")
		self.assertEqual(sheet["G8"].value, 12.34)
		self.assertEqual(sheet["I8"].value, -12.34)
		self.assertEqual(sheet.max_row, len(rows) + 6)

	def test_multi_account_sheets_repeat_their_own_identity(self):
		from openpyxl import load_workbook
		accounts = [account("bank", account_name="Bank / [CN]:*?"), account("other", account_name="Bank / [CN]:*?")]
		rows = books([], accounts=accounts, opening={"bank": 10, "other": 20})
		book = {"book_type": "detail", "filters": frappe._dict(company="Company A", from_date="2026-01-01", to_date="2026-03-31"),
			"currency": "CNY", "warnings": [], "rows": rows}
		with patch("china_finance.services.accounting_book_output._", side_effect=lambda text: text):
			workbook = load_workbook(BytesIO(make_xlsx(book)))
		self.assertEqual(len(workbook.worksheets), 2)
		self.assertEqual(len(set(workbook.sheetnames)), 2)
		for sheet in workbook:
			self.assertLessEqual(len(sheet.title), 31)
			self.assertNotRegex(sheet.title, r"[\[\]:*?/\\]")
			self.assertIn("Company A", sheet["A2"].value)
			self.assertIn("1002 - Bank / [CN]:*?", sheet["A4"].value)
			self.assertEqual(sheet.print_title_rows, "$1:$6")
		self.assertEqual([sheet["I7"].value for sheet in workbook], [10, 20])

	def test_print_identity_is_inside_each_repeated_header_and_escaped(self):
		from jinja2 import Environment
		from lxml import html
		rows = books([], accounts=[account(), account("cash", account_number="1001", account_name="<Cash>")], opening={"bank": 10, "cash": 20})
		book = {"book_type": "detail", "filters": frappe._dict(company="<Company>", from_date="2026-01-01", to_date="2026-03-31"),
			"currency": "CNY", "warnings": ["Long filter scope <warning>"], "rows": rows}
		with patch("china_finance.services.accounting_book_output._", side_effect=lambda text: text):
			columns = output_columns(True)
		template = Environment().from_string((Path(__file__).parents[1] / "templates/accounting_book.html").read_text())
		page = html.fromstring(template.render(book=book, sections=sections(book), columns=columns,
			total_width=sum(width for _, _, width in columns), title="Ledger", frappe={"lang": "en"},
			_=lambda text: text, format_date=str, format_amount=str))
		for table, label in zip(page.xpath("//table"), ["1002 - Bank", "1001 - <Cash>"], strict=True):
			head = table.find("thead")
			self.assertIn(label, head.text_content())
			self.assertIn("<Company>", head.text_content())
			self.assertIn("2026-01-01", head.text_content())
			self.assertIn("CNY", head.text_content())
			self.assertNotIn("Long filter scope", head.text_content())
			self.assertIn("Long filter scope <warning>", table.find("tbody").text_content())
		self.assertEqual(page.xpath("//company | //cash | //warning"), [])


if __name__ == "__main__":
	unittest.main()
