"""Counterexamples for the financial clock. Uses no provider or market data."""
from pit import latest, CASH


def fact(end, pub, avail, kind, cash):
    return dict(period_end=end, publication_ts_HKT=pub, available_trade_date=avail,
                period_type=kind, **{CASH: cash})


fy = fact('2019-12-31', '2020-03-20 08:10:00', '2020-03-20', 'FY', '1')
q1 = fact('2020-03-31', '2020-04-29 16:30:00', '2020-05-04', 'Q1', '')
h1 = fact('2020-06-30', '2020-08-25 07:30:00', '2020-08-25', 'H1', '-1')
group = [q1, fy, h1]
assert latest(group,'2020-03-19') is None
assert latest(group,'2020-03-20') is fy
assert latest(group,'2020-04-29') is fy
assert latest(group,'2020-05-04') is q1
assert latest(group,'2020-05-04',formal=True) is fy
assert latest(group,'2020-08-25',formal=True) is h1
print('PASS synthetic publication clock, incomplete OCF and formal period priority')
