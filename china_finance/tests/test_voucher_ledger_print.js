const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const source = fs.readFileSync(path.join(__dirname,
	"../china_finance/report/china_voucher_ledger/china_voucher_ledger.js"), "utf8");

function harness() {
	const calls = [];
	const context = vm.createContext({
		__: (text) => text,
		china_finance: { voucher_ledger_print: { render: async (data) => `rendered:${data}` } },
		frappe: {
			query_reports: {},
			throw: (message) => { throw new Error(message); },
			require: async () => {},
			call: async (args) => { calls.push(args); return { message: "server-data" }; },
		},
	});
	vm.runInContext(source, context);
	return { context, calls, settings: context.frappe.query_reports["China Voucher Ledger"] };
}

test("default print and PDF use the voucher paper without inherited letterheads", async () => {
	const { context } = harness();
	const calls = [];
	const windows = [];
	const accessLogs = [];
	context.frappe.render_grid = (options) => { windows.push(options); calls.push(options.print_settings); };
	const report = { report_name: "China Voucher Ledger", print_report: (settings) => calls.push(settings), pdf_report: (settings) => calls.push(settings),
		get_custom_format: async () => "{{ report._china_voucher_print_html }}",
		make_access_log: (...args) => accessLogs.push(args),
	};
	context.bind_voucher_print_settings(report);
	context.bind_voucher_print_settings(report);
	const original = { orientation: "Portrait", with_letter_head: 1, letter_head: { header: "Logo" }, repeat_header_footer: 1 };
	await report.print_report(original);
	await report.pdf_report(original);
	assert.equal(calls.length, 2);
	assert.equal(windows.length, 1);
	assert.equal(windows[0].title, "");
	assert.equal(windows[0].template, "{{ report._china_voucher_print_html }}");
	assert.equal(windows[0].report, report);
	assert.equal(report.report_name, "China Voucher Ledger");
	assert.deepEqual(accessLogs, [["Print", "PDF"]]);
	for (const settings of calls) {
		assert.equal(settings.orientation, "Landscape");
		assert.equal(settings.letter_head, null);
		assert.equal(settings.repeat_header_footer, 0);
	}
	assert.equal(original.orientation, "Portrait");
	for (const settings of [{ print_format: "Custom" }, { columns: ["account"] }]) {
		await report.print_report(settings);
		assert.equal(calls.at(-1), settings);
	}
	report.report_name = "General Ledger";
	report._china_inline_edit_state = { pending: true };
	await report.print_report(original);
	assert.equal(calls.at(-1), original);
	assert.equal(windows.length, 1);
});

test("printing reads unique voucher identities, not browser amounts or totals", async () => {
	const { settings, calls } = harness();
	const report = {
		get_filter_values: () => ({ company: "Company" }),
		get_data_for_print: () => [
			{ voucher_snapshot: "CAV-2", debit: 999 }, { voucher_snapshot: "CAV-2" },
			{ voucher_snapshot: "CAV-1" }, { is_total_row: true, voucher_snapshot: "CAV-2" },
		],
	};
	const template = await settings.get_pdf_format(report);
	assert.equal(JSON.stringify(calls[0].args.voucher_keys), '["CAV-2","CAV-1"]');
	assert.equal(Object.keys(calls[0].args).length, 2);
	assert.equal(report._china_voucher_print_html, "rendered:server-data");
	assert.equal(template, "{{ report._china_voucher_print_html }}");
});

test("dirty and pending edits cannot be printed", async () => {
	for (const state of [{ changes: new Map([["summary", "Unsaved"]]) }, { pending: true }]) {
		const { context, settings, calls } = harness();
		const report = { report_name: "China Voucher Ledger", _china_inline_edit_state: state, print_report() {}, pdf_report() {} };
		await assert.rejects(settings.get_pdf_format(report), /Save or cancel/);
		assert.equal(calls.length, 0);
		context.bind_voucher_print_settings(report);
		await assert.rejects(report.print_report({ columns: ["account"] }), /Save or cancel/);
	}
});

test("print and PDF await the active input, then reject its unsaved change", async () => {
	for (const method of ["print_report", "pdf_report"]) {
		const { context } = harness();
		let finish;
		let printed = false;
		const deactivated = [];
		const report = {
			report_name: "China Voucher Ledger",
			print_report() { printed = true; }, pdf_report() { printed = true; },
			datatable: { cellmanager: {
				$editingCell: {},
				submitEditing: () => new Promise((resolve) => { finish = () => {
					report._china_inline_edit_state = { changes: new Map([["summary", "New text"]]) };
					resolve();
				}; }),
				deactivateEditing: (submit) => deactivated.push(submit),
			} },
		};
		context.bind_voucher_print_settings(report);
		const printing = report[method]({ columns: ["account"] });
		assert.equal(printed, false);
		assert.deepEqual(deactivated, []);
		finish();
		await assert.rejects(printing, /Save or cancel/);
		assert.equal(printed, false);
		assert.deepEqual(deactivated, [false]);
	}
});

test("unchanged active input can print; editor validation failure cannot", async () => {
	for (const failed of [false, true]) {
		const { context } = harness();
		let printed = false;
		let deactivated = false;
		context.frappe.render_grid = () => { printed = true; };
		const report = { report_name: "China Voucher Ledger", print_report() { printed = true; }, pdf_report() {},
			get_custom_format: async () => "{{ report._china_voucher_print_html }}", make_access_log() {},
			datatable: { cellmanager: { $editingCell: {},
				async submitEditing() { if (failed) throw new Error("Invalid amount"); },
				deactivateEditing(submit) { assert.equal(submit, false); deactivated = true; },
			} },
		};
		context.bind_voucher_print_settings(report);
		if (failed) await assert.rejects(report.print_report({}), /Invalid amount/);
		else await report.print_report({});
		assert.equal(printed, !failed);
		assert.equal(deactivated, !failed);
	}
});

test("direct default-format preparation also checks the active input before fetching", async () => {
	const { settings, calls } = harness();
	const report = { datatable: { cellmanager: { $editingCell: {},
		async submitEditing() { report._china_inline_edit_state = { changes: new Map([["debit", 100]]) }; },
		deactivateEditing() {},
	} } };
	await assert.rejects(settings.get_pdf_format(report), /Save or cancel/);
	assert.equal(calls.length, 0);
});

test("printing cannot submit an editor while a voucher save is pending", async () => {
	const { context } = harness();
	let submitted = false;
	const report = { report_name: "China Voucher Ledger", _china_inline_edit_state: { pending: true },
		print_report() {}, pdf_report() {},
		datatable: { cellmanager: { $editingCell: {}, submitEditing() { submitted = true; } } },
	};
	context.bind_voucher_print_settings(report);
	await assert.rejects(report.pdf_report({}), /Save or cancel/);
	assert.equal(submitted, false);
});

test("native Frappe template interpolation never compiles voucher text", () => {
	const { context } = harness();
	const templateEngine = fs.readFileSync(path.join(__dirname,
		"../../../frappe/frappe/public/js/frappe/microtemplate.js"), "utf8");
	vm.runInContext(templateEngine, context);
	const html = '<section>&lt;script&gt;{% throw new Error("injected") %}{{ secret }}</section>';
	assert.equal(context.frappe.render_template("{{ report._china_voucher_print_html }}", {
		report: { _china_voucher_print_html: html },
	}), html);
});
