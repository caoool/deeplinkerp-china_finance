/* global china_finance */
frappe.provide("china_finance.voucher_ledger_print");

(() => {
	const css = `
		@page { size: A5 landscape; margin: 0; }
		.print-format { page-size: A5; orientation: Landscape; margin-top: 0; margin-bottom: 0;
			margin-left: 0; margin-right: 0; padding: 0 !important; max-width: none !important;
			background: transparent !important; border-radius: 0 !important; }
		.print-format > .letter-head, .print-format > #header-html,
		.print-format > #footer-html { display: none !important; }
		.cf-ledger-sheet, .cf-ledger-sheet * { box-sizing: border-box; }
		.cf-ledger-sheet { width: 210mm; height: 148mm; margin: 0 auto; padding: 8mm 18mm 12mm 16mm;
			background: white; color: #111; font: 9pt/1.35 "Noto Sans CJK SC", "Microsoft YaHei", Arial, sans-serif;
			page-break-after: always; break-after: page; }
		.cf-ledger-sheet:last-child { page-break-after: auto; break-after: auto; }
		.cf-ledger-head { position: relative; min-height: 19mm; }
		.cf-ledger-title { margin: 0 !important; padding: 0 !important; width: 100%;
			position: absolute; top: 0; text-align: center; font-size: 20pt; font-weight: normal; line-height: 1.4; }
		.cf-ledger-meta { position: relative; margin-left: auto; width: 43mm; font-size: 8pt; }
		.cf-ledger-meta > div { min-height: 5mm; overflow-wrap: anywhere; }
		.cf-ledger-company { margin-top: 1mm; max-width: 130mm; font-size: 8pt; overflow-wrap: anywhere; }
		.cf-ledger-status { font-size: 8pt; margin-left: 3mm; }
		.cf-ledger-body { position: relative; }
		.cf-ledger-table { width: 100%; table-layout: fixed; border-collapse: collapse;
			margin: 0 !important; color: #111; font-size: 9pt; line-height: 1.35; }
		.cf-ledger-table th, .cf-ledger-table td { border: 0.25mm solid #444 !important;
			padding: 1mm 0.6mm !important; vertical-align: middle !important; background: white !important; }
		.cf-ledger-table th { height: 12mm; font-size: 9pt; font-weight: normal; text-align: center; }
		.cf-ledger-entry { height: 15mm; }
		.cf-ledger-text { white-space: pre-wrap; overflow-wrap: anywhere; word-break: break-word; }
		.cf-ledger-amount { text-align: right; white-space: nowrap; font-size: 8.5pt; }
		.cf-ledger-total { height: 9mm; }
		.cf-ledger-total-label { display: inline-block; margin: 0 8mm 0 6mm; }
		.cf-ledger-total-words { overflow-wrap: anywhere; }
		.cf-ledger-attachments { position: absolute; top: 2mm; right: -5mm; width: 4mm;
			text-align: center; font-size: 7pt; line-height: 1.5; overflow-wrap: anywhere; }
		.cf-ledger-attachments span { display: block; }
		.cf-ledger-attachments-rotated { width: 60mm; right: -64mm; text-align: left; white-space: nowrap;
			transform: rotate(90deg); transform-origin: top left; }
		.cf-ledger-signatures { width: 100%; table-layout: fixed; border-collapse: collapse; margin: 1mm 0 0 !important; }
		.cf-ledger-signatures td { border: 0 !important; padding: 0.6mm 0 !important; vertical-align: top !important;
			font-size: 7.5pt; line-height: 1.4; overflow-wrap: anywhere; }
		.cf-ledger-continuation { text-align: center; font-size: 8pt; }
		@media screen { .cf-ledger-sheet { margin-bottom: 4mm; box-shadow: 0 0 3px #aaa; } }
		@media print {
			html, body, .print-format-gutter { margin: 0 !important; padding: 0 !important; }
			.cf-ledger-sheet { margin: 0; box-shadow: none; }
			.cf-ledger-table tr { page-break-inside: avoid; }
		}
	`;
	const escape = (value) => frappe.utils.escape_html(String(value ?? ""));
	const label = (value) => escape(__(value));

	function make_sheet(doc, voucher) {
		const sheet = doc.createElement("section");
		sheet.className = "cf-ledger-sheet";
		const attachment = voucher.attachment_count ?? "";
		const attachment_label = __("Attachment count");
		const chinese = (frappe.boot.lang || "").startsWith("zh");
		const vertical_label = chinese
			? Array.from(attachment_label).map((character) => `<span>${escape(character)}</span>`).join("")
			: escape(attachment_label);
		const attachment_html = chinese
			? `${vertical_label}<span>（</span><span>${escape(attachment)}</span><span>）</span>`
			: `${vertical_label}: ${escape(attachment)}`;
		sheet.innerHTML = `
			<header class="cf-ledger-head">
				<h1 class="cf-ledger-title">${label("记账凭证")}</h1>
				<div class="cf-ledger-meta">
					<div>${label("Date")}: ${escape(voucher.date)}</div>
					<div>${label("Voucher No.")}: ${escape(voucher.number)}</div>
					<div class="cf-ledger-page-number"></div>
				</div>
				<div class="cf-ledger-company">${label("Accounting entity")}　${escape(voucher.company)}
					<span class="cf-ledger-status">${escape(voucher.currency)} ${escape(voucher.status)}</span></div>
			</header>
			<div class="cf-ledger-body">
				<table class="cf-ledger-table">
					<colgroup><col style="width:32%"><col style="width:36%"><col style="width:16%"><col style="width:16%"></colgroup>
					<thead><tr><th>${label("摘要")}</th><th>${label("科目")}</th><th>${label("借方")}</th><th>${label("贷方")}</th></tr></thead>
					<tbody class="cf-ledger-entries"></tbody>
					<tbody><tr class="cf-ledger-total"><td colspan="2"><span class="cf-ledger-total-label">${label("合计")}</span><span class="cf-ledger-total-words">${escape(voucher.amount_in_words)}</span></td>
						<td class="cf-ledger-amount">${escape(voucher.total_debit)}</td><td class="cf-ledger-amount">${escape(voucher.total_credit)}</td></tr></tbody>
				</table>
				<aside class="cf-ledger-attachments${chinese ? "" : " cf-ledger-attachments-rotated"}">${attachment_html}</aside>
			</div>
			<table class="cf-ledger-signatures"><tr>
				<td>${label("Authorized by")}</td><td>${label("Posted by")}</td>
				<td>${label("Cashier")}</td><td>${label("Prepared by")}</td>
				<td>${label("Reviewed by")}</td><td>${label("Received by")}</td>
			</tr></table>`;
		return sheet;
	}

	function make_row(doc, entry) {
		const row = doc.createElement("tr");
		row.className = "cf-ledger-entry";
		row.innerHTML = `<td class="cf-ledger-text">${escape(entry.summary)}</td><td class="cf-ledger-text">${escape(entry.account)}</td>
			<td class="cf-ledger-amount">${escape(entry.debit)}</td><td class="cf-ledger-amount">${escape(entry.credit)}</td>`;
		return row;
	}

	function fits(sheet) {
		const bottom = sheet.querySelector(".cf-ledger-signatures").getBoundingClientRect().bottom;
		const padding = parseFloat(sheet.ownerDocument.defaultView.getComputedStyle(sheet).paddingBottom);
		return bottom <= sheet.getBoundingClientRect().bottom - padding - 2;
	}

	function paginate(doc, voucher) {
		const pages = [];
		let sheet;
		const next_page = () => {
			sheet = make_sheet(doc, voucher);
			doc.body.appendChild(sheet);
			pages.push(sheet);
		};
		next_page();
		const pending = voucher.entries.map((entry) => ({ ...entry }));
		while (pending.length) {
			const entry = pending.shift();
			let row = make_row(doc, entry);
			const body = sheet.querySelector(".cf-ledger-entries");
			body.appendChild(row);
			if (fits(sheet)) continue;
			row.remove();
			if (body.children.length) {
				pending.unshift(entry);
				next_page();
				continue;
			}
			// An unusually long summary/account may itself span several sheets.
			// Split text at code-point boundaries; show each amount only once.
			const summary = Array.from(entry.summary || "");
			const account = Array.from(entry.account || "");
			let low = 0;
			let high = Math.max(summary.length, account.length);
			while (low < high) {
				const middle = Math.ceil((low + high) / 2);
				row = make_row(doc, { ...entry, summary: summary.slice(0, middle).join(""), account: account.slice(0, middle).join("") });
				body.appendChild(row);
				if (fits(sheet)) low = middle;
				else high = middle - 1;
				row.remove();
			}
			if (!low) frappe.throw(__("Voucher header or totals exceed the printable area"));
			body.appendChild(make_row(doc, { ...entry, summary: summary.slice(0, low).join(""), account: account.slice(0, low).join("") }));
			pending.unshift({ summary: summary.slice(low).join(""), account: account.slice(low).join(""), debit: "", credit: "" });
			next_page();
		}
		pages.forEach((page, index) => {
			page.querySelector(".cf-ledger-page-number").textContent = __("Page {0} of {1}", [index + 1, pages.length]);
			if (index < pages.length - 1) {
				page.querySelector(".cf-ledger-total").innerHTML = `<td colspan="4" class="cf-ledger-continuation">${label("Continued on next page")}</td>`;
			}
		});
		return pages;
	}

	async function render(vouchers) {
		if (!vouchers?.length) frappe.throw(__("No vouchers to print"));
		// Isolate measurement from Desk styles. The same self-contained CSS goes
		// into the print window/PDF; no site data is inserted into executable code.
		const frame = document.createElement("iframe");
		frame.style.cssText = "position:fixed;left:-10000px;top:0;width:1000px;height:800px;visibility:hidden";
		document.body.appendChild(frame);
		try {
			const doc = frame.contentDocument;
			doc.open();
			doc.write(`<!DOCTYPE html><html><head><meta charset="utf-8"><style>${css}</style></head><body></body></html>`);
			doc.close();
			await doc.fonts.ready;
			const pages = vouchers.flatMap((voucher) => paginate(doc, voucher));
			return `<style>${css}</style>${pages.map((page) => page.outerHTML).join("")}`;
		} finally {
			frame.remove();
		}
	}

	china_finance.voucher_ledger_print = { render };
})();
