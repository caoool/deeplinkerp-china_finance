"""Pure, decimal accounting-book calculations shared by screen, print and Excel.

Amounts are in company currency. Opening entries affect balances, never turnover.
Input entries must already be permission-filtered and exclude cancelled GL entries.
"""

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal


ZERO = Decimal("0")
IDENTITY = ("account", "account_currency", "party_type", "party", "cost_center", "project")


def amount(value):
	return Decimal(str(value or 0))


def day(value):
	return date.fromisoformat(str(value)[:10])


def months(start, end):
	current = day(start).replace(day=1)
	while current <= day(end):
		next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
		yield current, next_month - timedelta(days=1)
		current = next_month


def normalize_journal_presentation(entries, source_rows):
	"""Restore red columns only with a complete source/GL group correspondence.

	A single matching amount or voucher_detail_no is not sufficient when GL has
	merged source lines. All identities, normalized signs, counts and amounts must
	match. Ambiguous groups retain the authoritative GL column representation.
	"""
	groups, sources = defaultdict(list), defaultdict(list)
	for row in entries:
		groups[tuple(row.get(key) or "" for key in IDENTITY)].append(row)
	for row in source_rows:
		sources[tuple(row.get(key) or "" for key in IDENTITY)].append(row)

	def signature(row, normalize=False):
		d, c = amount(row.get("debit")), amount(row.get("credit"))
		ad, ac = amount(row.get("debit_in_account_currency")), amount(row.get("credit_in_account_currency"))
		if normalize:
			d, c = max(d, ZERO) - min(c, ZERO), max(c, ZERO) - min(d, ZERO)
			ad, ac = max(ad, ZERO) - min(ac, ZERO), max(ac, ZERO) - min(ad, ZERO)
		return d, c, ad, ac

	for key, rows in groups.items():
		candidates = sources[key]
		if Counter(signature(row) for row in rows) != Counter(signature(row, True) for row in candidates):
			continue
		remaining = list(candidates)
		for row in rows:
			matches = [candidate for candidate in remaining if signature(candidate, True) == signature(row)]
			exact = [candidate for candidate in matches if candidate.get("name") == row.get("voucher_detail_no")]
			match = exact[0] if len(exact) == 1 else (matches[0] if len(matches) == 1 else None)
			if match is None:
				continue
			remaining.remove(match)
			for field in ("debit", "credit", "debit_in_account_currency", "credit_in_account_currency"):
				row[field] = match.get(field) or 0
			if match.get("user_remark"):
				row["remarks"] = match["user_remark"]
	return entries


def balance_columns(account, balance):
	if not balance:
		return "flat", ZERO
	credit_normal = (
		account.get("balance_must_be") == "Credit"
		or (not account.get("balance_must_be") and (
			account.get("root_type") in ("Liability", "Equity", "Income")
			or account.get("account_type") == "Accumulated Depreciation"
		))
	)
	return ("credit", -balance) if credit_normal else ("debit", balance)


def entry_order(row):
	"""Use authorized formal numbering; keep a stable fallback for pending rows."""
	sequence = int(row.get("voucher_sequence_number") or 0)
	word = row.get("voucher_word") or ""
	numbered = bool(word and sequence > 0 and row.get("voucher_number"))
	return (
		str(row["posting_date"]), not numbered, word if numbered else "", sequence if numbered else 0,
		str(row.get("voucher_type") or ""), str(row.get("voucher_no") or ""),
		str(row.get("creation") or ""), str(row.get("name") or ""),
	)


def build_book_rows(accounts, entries, opening, start, end, fiscal_starts, *, detail=False,
		activation_date=None, max_rows=100000):
	"""Build complete account sections. Never calculate balances from page slices.

	`accounts` includes each display account and its authorized `ledger_accounts`.
	`opening` is aggregated strictly before the first fiscal year in the query;
	`entries` starts at that fiscal year, not at the selected month.
	"""
	start, end = day(start), day(end)
	by_account = defaultdict(list)
	for entry in entries:
		by_account[entry["account"]].append(entry)
	result = []
	for account in accounts:
		ledger_accounts = account["ledger_accounts"]
		lines = [row for name in ledger_accounts for row in by_account[name]]
		lines.sort(key=entry_order)
		balance = sum((amount(opening.get(name)) for name in ledger_accounts), ZERO)
		turnover = defaultdict(lambda: [ZERO, ZERO])
		visible = defaultdict(list)
		for row in lines:
			posting_date = day(row["posting_date"])
			d, c = amount(row.get("debit")), amount(row.get("credit"))
			is_opening = row.get("is_opening") == "Yes"
			if not is_opening:
				totals = turnover[posting_date.replace(day=1)]
				totals[0] += d
				totals[1] += c
			if posting_date < start or (posting_date == start and is_opening):
				balance += d - c
			elif posting_date <= end:
				visible[posting_date.replace(day=1)].append(row)
		if not balance and not visible and not any(d or c for d, c in turnover.values()) and not account.get("show_zero"):
			continue

		def append(kind, posting_date, debit=None, credit=None, *, row_balance=None, **extra):
			direction, value = balance_columns(account, balance if row_balance is None else row_balance)
			result.append({
				"row_kind": kind, "account": account["name"],
				"account_number": account.get("account_number") or "",
				"account_name": account.get("account_name") or account["name"],
				"posting_date": posting_date.isoformat(), "period": posting_date.strftime("%Y-%m"),
				"debit": debit, "credit": credit,
				"balance_direction": direction, "balance": value, **extra,
			})
			if len(result) > max_rows:
				raise OverflowError("accounting_book_row_limit")

		append("year_opening" if start == day(fiscal_starts[start]) else "opening", start)
		for month, month_end in months(start, end):
			adjustment = [ZERO, ZERO]
			for row in visible[month]:
				d, c = amount(row.get("debit")), amount(row.get("credit"))
				balance += d - c
				is_opening = row.get("is_opening") == "Yes"
				if is_opening:
					adjustment[0] += d
					adjustment[1] += c
				if detail:
					append("opening_adjustment" if is_opening else "transaction", day(row["posting_date"]), d, c,
						remarks=row.get("remarks") or "", voucher_type=row.get("voucher_type"),
						voucher_no=row.get("voucher_no"), voucher_number=row.get("voucher_number"),
						business_date=row.get("business_date"), against=row.get("against") or "",
						ledger_account=row["account"], can_open=row.get("can_open", False),
						number_pending=row.get("number_pending", False))
			if not detail and any(adjustment):
				# General books show the opening adjustment before monthly turnover.
				# Its balance must exclude that month's non-opening movements.
				append("opening_adjustment", month_end, *adjustment,
					row_balance=balance - turnover[month][0] + turnover[month][1])
			append("month_total", month_end, *turnover[month])
			fy_start = day(fiscal_starts[month])
			ytd = [sum((values[i] for key, values in turnover.items() if fy_start <= key <= month), ZERO) for i in (0, 1)]
			incomplete = bool(activation_date and fy_start < day(activation_date) <= month_end)
			append("ytd_since_activation" if incomplete else "ytd", month_end, *ytd)
	return result
