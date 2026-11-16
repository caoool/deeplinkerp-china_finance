from decimal import Decimal
from unittest.mock import patch

import frappe
import pytest

from china_finance.services import voucher_print as printing


@pytest.fixture(autouse=True)
def translations_without_site():
	with patch.object(printing, "_", side_effect=lambda message: message):
		yield


@pytest.mark.parametrize(("value", "expected"), [
	("0", "零元整"), ("1500", "壹仟伍佰元整"), ("10", "壹拾元整"),
	("1001.05", "壹仟零壹元零伍分"), ("0.01", "零元零壹分"),
	("100010001.10", "壹亿零壹万零壹元壹角整"), ("100000001", "壹亿零壹元整"),
	("100100000", "壹亿零壹拾万元整"), ("1000000000001", "壹兆零壹元整"),
	("-180.01", "负壹佰捌拾元零壹分"), ("1.995", "贰元整"), ("-0.001", "零元整"),
])
def test_uppercase_money(value, expected):
	assert printing.chinese_money_in_words(value) == expected


def row(key="CAV-1", **values):
	return frappe._dict({
		"voucher_snapshot": key, "source_doctype": "Journal Entry", "source_name": "JE-1",
		"statutory_number": "记1", "posting_date": "2026-10-10", "currency": "CNY",
		"voucher_status": 1, "remarks": "Payment", "account_label": "1002 Bank", "debit": 10, "credit": 0,
		**values,
	})


@pytest.fixture
def api():
	with (
		patch.object(printing, "get_report_doc") as access,
		patch.object(frappe, "has_permission", return_value=True) as permission,
		patch.object(printing, "execute") as execute,
		patch.object(printing, "_get_metadata", return_value={}) as metadata,
		patch.object(printing, "_format_voucher", side_effect=lambda rows, meta, company: rows) as formatter,
		patch.object(frappe, "throw", side_effect=frappe.ValidationError),
	):
		yield frappe._dict(access=access, permission=permission, execute=execute, metadata=metadata, formatter=formatter)


FILTERS = {"company": "Test Company", "from_date": "2026-10-01", "to_date": "2026-10-31"}


def test_filtered_print_expands_entire_voucher_without_changing_filters(api):
	filters = {**FILTERS, "account": "1002", "search_text": "Payment", "voucher_status": "已记账"}
	original = filters.copy()
	first, second = row(), row(credit=10, debit=0)
	def execute(query):
		filtered = bool(query.get("account"))
		query["voucher_status"] = "Posted"
		return [], [first] if filtered else [first, second, row("OTHER")]
	api.execute.side_effect = execute
	result = printing.get_voucher_print_data(filters, ["CAV-1", "CAV-1"])
	assert result == [[first, second]]
	assert filters == original
	assert "account" not in api.execute.call_args.args[0]
	assert "search_text" not in api.execute.call_args.args[0]
	assert api.execute.call_args.args[0]["company"] == FILTERS["company"]
	api.access.assert_called_once_with("China Voucher Ledger")
	api.permission.assert_any_call("Journal Entry", "print", "JE-1", throw=True)


def test_unfiltered_print_preserves_report_order_and_avoids_second_query(api):
	api.execute.return_value = [], [row(), row("CAV-2")]
	result = printing.get_voucher_print_data(FILTERS, ["CAV-2", "CAV-1"])
	assert [group[0].voucher_snapshot for group in result] == ["CAV-2", "CAV-1"]
	assert api.execute.call_count == 1


def test_client_cannot_print_unknown_or_other_company_identity(api):
	api.execute.return_value = [], [row()]
	with pytest.raises(frappe.ValidationError):
		printing.get_voucher_print_data(FILTERS, ["FORGED"])
	api.metadata.assert_not_called()


def test_source_print_permission_is_required(api):
	api.execute.return_value = [], [row()]
	api.permission.side_effect = [True, frappe.PermissionError]
	with pytest.raises(frappe.PermissionError):
		printing.get_voucher_print_data(FILTERS, ["CAV-1"])
	api.metadata.assert_not_called()


def test_report_permission_is_required(api):
	api.access.side_effect = frappe.PermissionError
	with pytest.raises(frappe.PermissionError):
		printing.get_voucher_print_data(FILTERS, ["CAV-1"])
	api.execute.assert_not_called()


@pytest.mark.parametrize(("visible_ids", "total_count"), [
	(["GL-1"], 2),
	(["GL-1", "GL-2"], 4),  # Even a balanced visible subset is incomplete.
	(["GL-1", "GL-1"], 2),
	(["GL-1", None], 2),
	(["GL-1", ""], 2),
	(["GL-1", "GL-2"], 0),
])
def test_partial_pending_vouchers_fail_before_formatting(api, visible_ids, total_count):
	key = "pending:Journal Entry:JE-1"
	api.execute.return_value = [], [row(
		key, snapshot_pending=True, gl_entry=name,
		debit=100 if index == 0 else 0, credit=0 if index == 0 else 100,
	) for index, name in enumerate(visible_ids)]
	counts = [frappe._dict(voucher_no="JE-1", entry_count=total_count)] if total_count else []
	with patch.object(frappe, "get_all", return_value=counts) as query:
		with pytest.raises(frappe.ValidationError):
			printing.get_voucher_print_data(FILTERS, [key])
		assert query.call_args.kwargs["fields"] == ["voucher_no", {"COUNT": "name", "as": "entry_count"}]
		assert query.call_args.kwargs["filters"] == {
			"company": "Test Company", "voucher_type": "Journal Entry", "voucher_no": ["in", ["JE-1"]],
			"is_cancelled": 0,
		}
	api.metadata.assert_not_called()
	api.formatter.assert_not_called()


def test_complete_pending_vouchers_remain_printable(api):
	key = "pending:Journal Entry:JE-1"
	rows = [row(key, snapshot_pending=True, gl_entry="GL-1"), row(key, snapshot_pending=True, gl_entry="GL-2", debit=0, credit=10)]
	api.execute.return_value = [], rows
	with patch.object(frappe, "get_all", return_value=[frappe._dict(voucher_no="JE-1", entry_count=2)]):
		assert printing.get_voucher_print_data(FILTERS, [key]) == [rows]
	api.formatter.assert_called_once()


def test_completeness_counts_are_separate_for_source_types_and_skip_formal_vouchers(api):
	keys = ["pending:Journal Entry:SAME", "pending:Payment Entry:SAME", "CAV-1"]
	api.execute.return_value = [], [
		row(keys[0], snapshot_pending=True, source_name="SAME", gl_entry="GL-J1"),
		row(keys[0], snapshot_pending=True, source_name="SAME", gl_entry="GL-J2"),
		row(keys[1], snapshot_pending=True, source_doctype="Payment Entry", source_name="SAME", gl_entry="GL-P1"),
		row(keys[1], snapshot_pending=True, source_doctype="Payment Entry", source_name="SAME", gl_entry="GL-P2"),
		row(),
	]
	with patch.object(frappe, "get_all", return_value=[frappe._dict(voucher_no="SAME", entry_count=2)]) as query:
		assert len(printing.get_voucher_print_data(FILTERS, keys)) == 3
		assert query.call_count == 2
		assert {call.kwargs["filters"]["voucher_type"] for call in query.call_args_list} == {"Journal Entry", "Payment Entry"}
		assert all(call.kwargs["filters"]["voucher_no"] == ["in", ["SAME"]] for call in query.call_args_list)


def test_source_permission_denied_before_completeness_count(api):
	key = "pending:Journal Entry:JE-1"
	api.execute.return_value = [], [row(key, snapshot_pending=True, gl_entry="GL-1")]
	api.permission.side_effect = [True, frappe.PermissionError]
	with patch.object(frappe, "get_all") as query:
		with pytest.raises(frappe.PermissionError):
			printing.get_voucher_print_data(FILTERS, [key])
		query.assert_not_called()


@pytest.mark.parametrize("keys", [[], [None], "CAV-1", [{"name": "CAV-1"}]])
def test_invalid_keys_rejected(api, keys):
	with pytest.raises((frappe.ValidationError, ValueError)):
		printing.get_voucher_print_data(FILTERS, keys)
	api.execute.assert_not_called()


def test_formatting_uses_complete_rows_and_keeps_zero_empty_and_status():
	with (
		patch.object(printing, "get_field_precision", return_value=2),
		patch.object(printing, "fmt_money", side_effect=lambda value, **kwargs: f"{value:,.2f}"),
		patch.object(printing, "formatdate", side_effect=str),
		patch.object(printing, "amount_in_words", return_value="壹仟伍佰元整") as words,
	):
		result = printing._format_voucher([
			row(debit=1000, voucher_status=0), row(debit=500), row(debit=0, credit=1500),
		], {"prepared_by": "Test Maker"}, "Test Company")
		assert result["total_debit"] == result["total_credit"] == "1,500.00"
		assert result["entries"][0]["credit"] == ""
		assert result["status"] == "未记账"
		assert result["reviewed_by"] == result["posted_by"] == ""
		assert result["attachment_count"] is None
		words.assert_called_once_with(Decimal("1500.00"), "CNY", 2)


def test_metadata_reads_only_authorized_ids_and_resolves_names():
	with patch.object(frappe, "get_all", side_effect=[
		[frappe._dict(name="CAV-1", prepared_by="maker", reviewed_by="reviewer", attachment_count=2)],
		[["JE-2", "maker"]], [["maker", "张三"], ["reviewer", "李四"]],
	]) as query:
		metadata = printing._get_metadata([row(), row("draft:JE-2", draft_name="JE-2", source_name="JE-2")], "Test Company")
		assert metadata["CAV-1"]["prepared_by"] == "张三"
		assert metadata["CAV-1"]["reviewed_by"] == "李四"
		assert metadata["CAV-1"]["attachment_count"] == 2
		assert metadata["draft:JE-2"]["posted_by"] == ""
		assert query.call_args_list[0].kwargs["filters"]["name"] == ["in", ["CAV-1"]]
