#!/usr/bin/env python3
"""Parser tests — run: python3 test_parser.py"""
from datetime import datetime, timedelta
from app import WIB, parse_budget, parse_deadline, parse_task

NOW = datetime(2026, 12, 26, 10, 0, tzinfo=WIB)
cases = []

def check(name, got, want):
    cases.append((name, got == want, got, want))

check("besok jam 19:00", parse_deadline("Besok jam 19:00 submit", NOW),
      datetime(2026, 12, 27, 19, 0, tzinfo=WIB))
check("lusa", parse_deadline("lusa pagi", NOW).date(), (NOW + timedelta(days=2)).date())
check("tomorrow", parse_deadline("tomorrow at 09:30", NOW),
      datetime(2026, 12, 27, 9, 30, tzinfo=WIB))
check("26 des", parse_deadline("deadline 26 des jam 23:00", NOW),
      datetime(2026, 12, 26, 23, 0, tzinfo=WIB))
check("jan 1", parse_deadline("submit jan 1", NOW).date(), datetime(2027, 1, 1).date())
check("1 jan 2027 rollover", parse_deadline("1 jan", NOW).year, 2027)
check("ISO", parse_deadline("due 2027-01-01", NOW).date(), datetime(2027, 1, 1).date())
check("tanpa tanggal", parse_deadline("nanti saja", NOW), None)
check("Rp50rb", parse_budget("budget Rp50rb"), 50000)
check("Rp0", parse_budget("budget Rp0"), 0)
check("50k budget", parse_budget("budget 50k"), 50000)
check("$5", parse_budget("budget $5"), 92000)
check("Rp1,5jt-ish Rp2jt", parse_budget("Rp2jt"), 2000000)
check("tanpa budget", parse_budget("gratis saja"), None)
t = parse_task("Besok jam 19:00 submit Hack-mas, budget Rp0, penting!", "", NOW)
check("task priority", t["priority"], True)
check("task budget", t["budget_idr"], 0)

failed = [c for c in cases if not c[1]]
for name, ok, got, want in cases:
    print(("PASS" if ok else "FAIL"), name, "" if ok else f"got={got!r} want={want!r}")
print(f"\n{len(cases) - len(failed)}/{len(cases)} passed")
raise SystemExit(1 if failed else 0)
