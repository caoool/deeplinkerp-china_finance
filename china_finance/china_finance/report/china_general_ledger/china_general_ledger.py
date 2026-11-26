from china_finance.services.accounting_books import execute_book


def execute(filters=None):
	return execute_book(filters, "general")
