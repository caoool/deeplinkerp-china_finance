// Run: node china_finance/tests/test_accounting_books.js
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const escape_html = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
let prefilter, posted, removed = false;
const context = {
	URL, URLSearchParams, setTimeout: fn => fn(),
	$: {ajaxPrefilter: fn => {prefilter = fn;}},
	window: {location: new URL("http://erp.test/desk/query-report/China%20Subsidiary%20Ledger")},
	open_url_post: (url, data, new_window) => {posted = {url, data, new_window}; return {remove() {removed = true;}};},
	china_finance: {}, __: value => value, format_number: value => Number(value).toFixed(2),
	frappe: {provide() {}, utils: {escape_html}, query_report: {report_name: "China General Ledger"},
		datetime: {year_start: () => "2026-01-01", month_end: () => "2026-10-31", str_to_user: value => value}},
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(path.join(__dirname, "../public/js/accounting_books.js"), "utf8"), context);
const books = context.china_finance.accounting_books;
const filters = {company: "A", from_date: "2026-01-01", to_date: "2026-10-31", account_level: "2", cost_center: "CC"};
const drilled = books.drill_filters(filters, {account: "Bank A", row_kind: "month_total", period: "2026-10", posting_date: "2026-10-31"});
assert.equal(drilled.company, "A");
assert.equal(drilled.cost_center, "CC");
assert.equal(drilled.from_date, "2026-10-01");
assert.equal(drilled.to_date, "2026-10-31");
assert.deepEqual(Array.from(drilled.account), ["Bank A"]);
assert.equal(drilled.account_level, undefined);
assert.equal(filters.from_date, "2026-01-01");
const row = {row_kind: "transaction"};
const formatted = books.formatter('<img src=x onerror="bad">', 0, {fieldname: "summary"}, row);
assert(!formatted.includes("<img"));
assert(books.formatter(-12.3, 0, {fieldname: "balance"}, row).includes("-12.30"));
assert.equal(books.formatter(0, 0, {fieldname: "debit"}, row), "");
const link = books.formatter("Monthly total", 7, {fieldname: "summary"}, {row_kind: "month_total"});
assert(link.includes('data-book-drill="7"'));
const nativeRow = Object.assign([], {meta: {rowIndex: 3}});
assert(books.formatter("Monthly total", nativeRow, {fieldname: "summary"}, {row_kind: "month_total"}).includes('data-book-drill="3"'));
const options = books.settings("general").get_datatable_options({columns: [{id: "account"}, {id: "name"}, {id: "debit"}]});
assert.equal(options.inlineFilters, false);
assert(options.columns.every(column => column.sortable === false && column.dropdown === false));
assert(options.columns[0].sticky && !options.columns[2].sticky);
assert.equal(books.settings("detail").filters.find(field => field.fieldname === "account_level").hidden, true);
assert.equal(books.settings("detail").filters.find(field => field.fieldname === "account").options, "Account");

async function transport_tests() {
	const many = {...filters, account: Array.from({length: 100}, (_,i) => `${660201+i} - 管理费用—办公费用 - 示例公司`)};
	const body = new URLSearchParams({report_name: "China Subsidiary Ledger", filters: JSON.stringify(many)}).toString();
	assert(body.length > 4094);
	const options = {url: "/api/method/frappe.desk.query_report.run", type: "GET", data: body, headers: {"X-Frappe-CSRF-Token": "test"}};
	prefilter(options);
	assert.equal(options.type, "POST"); assert.equal(options.data, body);
	assert.equal(options.headers["X-Frappe-CSRF-Token"], "test");
	for (const other of [
		{...options, type: "GET", data: new URLSearchParams({report_name: "General Ledger"}).toString()},
		{...options, type: "GET", url: "https://other.test/api/method/frappe.desk.query_report.run"},
		{...options, type: "GET", url: "/api/method/other"},
	]) {prefilter(other); assert.equal(other.type, "GET");}

	const report = {report_name: "China Subsidiary Ledger", get_filter_values: () => many, get_url_with_filters: () => "native-other-url", filters: []};
	const long_url = new URL(books.book_url(report));
	assert.equal(long_url.search, "", "long filters must not enter the reload request or Referer header");
	assert(long_url.hash.length > 4094);
	const restored = {};
	report.filters = Object.keys(many).map(fieldname => ({df: {fieldname}, set_value: async value => {restored[fieldname] = value;}}));
	context.window.location = long_url;
	await books.bind_transport(report);
	assert.equal(JSON.stringify(restored), JSON.stringify(many));
	assert.equal(report.get_url_with_filters(), long_url.href);
	report.report_name = "General Ledger";
	assert.equal(report.get_url_with_filters(), "native-other-url", "other reports retain their native URL behavior");
	report.report_name = "China Subsidiary Ledger";
	report.get_filter_values = () => filters;
	const short_url = new URL(books.book_url(report));
	assert.equal(short_url.hash, ""); assert.equal(short_url.searchParams.get("company"), "A");

	report.get_filter_values = () => many;
	books.export_excel(report, "detail");
	assert.equal(posted.url, "/api/method/china_finance.services.accounting_book_output.export_book");
	assert.equal(posted.data.filters, many); assert.equal(posted.data.book_type, "detail");
	assert(posted.new_window && removed);
}
transport_tests().then(() => console.log("PASS: ledger display, 100-account POST transport, fragment reload, report isolation and POST export"));
