/* global china_finance, __, format_number, open_url_post */
frappe.provide("china_finance.accounting_books");

(() => {
	const api = "china_finance.services.accounting_books.";
	const output = "china_finance.services.accounting_book_output.";
	const names = {general: "China General Ledger", detail: "China Subsidiary Ledger"};
	const is_book = name => Object.values(names).includes(name);
	const fragment_key = "accounting_book_filters";
	// Keep native QueryReport callbacks, aborts and CSRF handling. Only these
	// two reports change transport; filters must not grow the request line.
	function post_book_query(options) {
		let url;
		try { url = new URL(options.url, window.location.href); } catch { return; }
		if (url.origin !== window.location.origin || url.pathname !== "/api/method/frappe.desk.query_report.run") return;
		const data = new URLSearchParams(options.data || {});
		if (is_book(data.get("report_name")) && options.type === "GET") options.type = "POST";
	}
	$.ajaxPrefilter(post_book_query);

	function book_url(report) {
		const url = new URL(window.location.href);
		url.search = ""; url.hash = "";
		const filters = report.get_filter_values();
		for (const [key, value] of Object.entries(filters)) {
			if (Array.isArray(value) && !value.length) continue;
			url.searchParams.set(key, Array.isArray(value) ? JSON.stringify(value) : value);
		}
		if (url.href.length > 1800) {
			// Fragments survive reload/share without entering HTTP request lines
			// or Referer headers. No filters or credentials are stored server-side.
			url.search = "";
			url.hash = new URLSearchParams({[fragment_key]: JSON.stringify({report: report.report_name, filters})}).toString();
		}
		return url.href;
	}

	async function bind_transport(report) {
		if (!report._book_native_url) {
			report._book_native_url = report.get_url_with_filters;
			report.get_url_with_filters = function (...args) {
				return is_book(this.report_name) ? book_url(this) : this._book_native_url.apply(this, args);
			};
		}
		const encoded = new URLSearchParams(window.location.hash.slice(1)).get(fragment_key);
		if (!encoded) return;
		let saved;
		try { saved = JSON.parse(encoded); } catch { frappe.throw(__("Invalid accounting book filters")); }
		if (saved?.report !== report.report_name) return;
		if (!saved.filters || typeof saved.filters !== "object" || Array.isArray(saved.filters)) frappe.throw(__("Invalid accounting book filters"));
		const previous = report._no_refresh; report._no_refresh = true;
		try {
			for (const filter of report.filters) if (Object.hasOwn(saved.filters, filter.df.fieldname)) {
				await filter.set_value(saved.filters[filter.df.fieldname]);
			}
		} finally { report._no_refresh = previous; }
	}

	function export_excel(report, type) {
		const form = open_url_post(`/api/method/${output}export_book`, {filters: current_filters(report), book_type: type}, true);
		setTimeout(() => form?.remove(), 0);
	}
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	const advanced = ["finance_book", "cost_center", "project", "party_type", "party"];
	const filters_for = type => [
		{fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			get_query: () => ({query: "china_finance.services.company_context.search_companies"})},
		{fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.year_start()},
		{fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.month_end()},
		{fieldname: "account", label: __("Account"), fieldtype: "MultiSelectList", options: "Account",
			get_data: txt => {
				const company = frappe.query_report.get_filter_value("company");
				return company ? frappe.db.get_link_options("Account", txt, {company}) : [];
			}},
		{fieldname: "account_level", label: __("Account Level"), fieldtype: "Select", default: "1", hidden: type === "detail",
			options: [{value: "0", label: __("All Levels")}, ...[1, 2, 3, 4, 5, 6].map(value => ({value: String(value), label: String(value)}))]},
		{fieldname: "include_children", label: __("Show child account sections"), fieldtype: "Check", default: 0, hidden: type === "detail"},
		{fieldname: "show_zero_values", label: __("Show zero balances"), fieldtype: "Check", default: 0},
		{fieldname: "finance_book", label: __("Finance Book"), fieldtype: "Link", options: "Finance Book", hidden: 1},
		{fieldname: "cost_center", label: __("Cost Center"), fieldtype: "Link", options: "Cost Center", hidden: 1,
			get_query: () => ({filters: {company: frappe.query_report.get_filter_value("company")}})},
		{fieldname: "project", label: __("Project"), fieldtype: "Link", options: "Project", hidden: 1,
			get_query: () => ({filters: {company: frappe.query_report.get_filter_value("company")}})},
		{fieldname: "party_type", label: __("Party Type"), fieldtype: "Select", options: "\nCustomer\nSupplier\nEmployee\nShareholder", hidden: 1,
			on_change: async report => {await report.set_filter_value("party", ""); report.refresh();}},
		{fieldname: "party", label: __("Party"), fieldtype: "Dynamic Link", options: "party_type", hidden: 1},
	];

	function drill_filters(filters, row) {
		const result = {...filters, account: [row.account]};
		delete result.account_level;
		delete result.include_children;
		if (row.row_kind === "month_total") {
			result.from_date = `${row.period}-01`;
			result.to_date = row.posting_date;
		}
		return result;
	}

	function formatter(value, row_index, column, row, default_formatter) {
		if (!row) return default_formatter(value, row_index, column, row);
		const index = typeof row_index === "number" ? row_index : row_index?.meta?.rowIndex;
		let text;
		if (["debit", "credit", "balance"].includes(column.fieldname)) {
			text = value == null || Number(value) === 0 ? "" : escape(format_number(value, null, 2));
			if (Number(value) < 0) text = `<span class="text-danger">${text}</span>`;
		} else if (["posting_date", "business_date"].includes(column.fieldname)) {
			text = value ? escape(frappe.datetime.str_to_user(value)) : "";
		} else text = escape(value);
		if (["account_number", "account_name"].includes(column.fieldname) && frappe.query_report.report_name === names.general) {
			text = `<a href="#" data-book-drill="${index}">${text}</a>`;
		} else if (column.fieldname === "summary" && row.row_kind === "month_total" && frappe.query_report.report_name === names.general) {
			text = `<a href="#" data-book-drill="${index}">${text}</a>`;
		} else if (column.fieldname === "voucher_number" && row.can_open) {
			text = `<a href="#" data-book-voucher="${index}">${text}</a>`;
		}
		if (column.fieldname === "voucher_number" && row.number_pending) {
			text += ` <span class="text-muted" title="${escape(__("Official voucher number pending"))}">＊</span>`;
		}
		return row.row_kind === "transaction" ? text : `<strong>${text}</strong>`;
	}

	function current_filters(report) {
		const filters = report.get_filter_values();
		if (!filters?.company || !filters.from_date || !filters.to_date) frappe.throw(__("Please select a company and date range"));
		return filters;
	}

	async function print(report, type) {
		const filters = current_filters(report);
		const target = window.open("", "_blank");
		if (!target) {frappe.msgprint(__("Please allow pop-ups to print the accounting book.")); return;}
		target.document.body.textContent = __("Loading...");
		try {
			const html = await frappe.xcall(output + "print_book", {filters, book_type: type});
			if (target.closed) return;
			target.document.open(); target.document.write(html); target.document.close();
			await target.document.fonts?.ready;
			target.focus(); target.print();
		} catch (error) {target.close(); throw error;}
	}

	async function adjacent(report, direction) {
		const filters = current_filters(report);
		if ((filters.account || []).length > 1) frappe.throw(__("Select one leaf account to use previous or next account."));
		const before = JSON.stringify(filters);
		const name = await frappe.xcall(api + "adjacent_account", {company: filters.company, account: filters.account?.[0], direction});
		// Do not apply an old response after a company/filter/route change.
		if (report.report_name !== names.detail || before !== JSON.stringify(report.get_filter_values())) return;
		if (name) await report.set_filter_value("account", [name]);
		else frappe.show_alert({message: __("No more accounts"), indicator: "blue"});
	}

	function settings(type) {
		return {
			filters: filters_for(type), formatter,
			onload: async report => {
				await bind_transport(report);
				if (!report.get_filter_value("company")) await report.set_filter_value("company",
					china_finance.company_context?.default_company() || frappe.defaults.get_user_default("Company"));
				china_finance.company_context?.bind_report(report);
				report.page.add_inner_button(__("Advanced Filters"), () => {
					const show = !!report.get_filter("finance_book").df.hidden;
					for (const name of advanced) {
						const filter = report.get_filter(name);
						filter.df.hidden = !show; filter.refresh();
					}
				});
				report.page.add_inner_button(__("Export Ledger Excel"), () => export_excel(report, type));
				report.page.add_inner_button(__("Print Ledger"), () => print(report, type));
				if (type === "detail") {
					report.page.add_inner_button(__("Previous Account"), () => adjacent(report, -1));
					report.page.add_inner_button(__("Next Account"), () => adjacent(report, 1));
					report.page.add_inner_button(__("China General Ledger"), () => frappe.set_route("query-report", names.general, current_filters(report)));
				}
				report.$report.off("click.cf_accounting_book").on("click.cf_accounting_book", "[data-book-drill], [data-book-voucher]", function (event) {
					event.preventDefault();
					const index = Number(this.dataset.bookDrill ?? this.dataset.bookVoucher);
					const row = report.data[index];
					if (!row) return;
					if (this.dataset.bookDrill !== undefined) frappe.set_route("query-report", names.detail, drill_filters(report._book_filters, row));
					else if (row.can_open) frappe.set_route("Form", row.voucher_type, row.voucher_no);
				});
			},
			after_refresh: report => {report._book_filters = {...report.get_filter_values()};},
			get_datatable_options: options => ({...options, inlineFilters: false, checkboxColumn: false,
				// Sorting/filtering a completed book locally would break running balances.
				columns: options.columns.map((column, index) => ({...column, sticky: index < 2, sortable: false, dropdown: false}))}),
			after_datatable_render: table => china_finance.datatable_layout?.bind_full_width(frappe.query_report, table),
		};
	}
	china_finance.accounting_books = {settings, drill_filters, formatter, book_url, bind_transport, export_excel};
})();
