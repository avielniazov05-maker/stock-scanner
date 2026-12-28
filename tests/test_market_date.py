from scanner.run_scan import market_date

def test_one_late_stock_does_not_decide():
    assert market_date(["2026-12-16"] + ["2026-12-17"] * 9) == "2026-12-17"

def test_holiday_keeps_last_trading_day():
    assert market_date(["2026-12-24"] * 5) == "2026-12-24"

def test_empty():
    assert market_date([]) is None
