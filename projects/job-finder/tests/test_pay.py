import unittest

from job_finder.pay import parse_pay


class ParsePay(unittest.TestCase):
    def ranges(self, text):
        return [(pay.low, pay.high, pay.currency, pay.period) for pay in parse_pay(text)]

    def test_yearly_ranges(self):
        for text in ("$80K–$90K", "$80,000 - $90,000", "$80-90K", "$80,000.00 to $90,000.00 per year",
                     "$80,000—$90,000 USD", "USD 80,000 - 90,000", "80,000 - 90,000 USD annually",
                     "Pay: $80k - $90k, plus bonus and equity", "$80K – $90K • Offers Equity",
                     "The base salary is $80,000 - $90,000, 401k match and a $500 stipend",
                     "between $80,000 and $90,000", "$80,000/yr - $90,000/yr",
                     "Pay, not including bonus or equity, is $80,000-$90,000",
                     "$80,000 - $90,000, 40 hours per week"):
            with self.subTest(text):
                self.assertEqual(self.ranges(text), [(80000, 90000, "USD", "year")])

    def test_hourly_is_converted_and_labelled(self):
        for text in ("$40 - $50 per hour", "$40.00/hr - $50.00/hr", "$40-50 hourly",
                     "Hourly range: $40 - $50"):
            with self.subTest(text):
                [pay] = parse_pay(text)
                self.assertEqual(pay.yearly(), (83200, 104000))
                self.assertIn("converted", pay.describe())

    def test_other_money_is_ignored(self):
        for text in ("We raised $20M funding", "$20-30 million in revenue", "$20M - $30M",
                     "a 401k match of $5,000 - $10,000", "sign-on bonus of $20,000 - $30,000",
                     "$20,000 - $30,000 signing bonus", "Relocation budget:\n$20,000 - $30,000",
                     "a stipend of $1,000 per year", "$5 - $10", "2024 - 2025", "", "50 - 60 people"):
            with self.subTest(text):
                self.assertEqual(self.ranges(text), [])

    def test_other_currencies(self):
        for text, currency in (("€80,000 - €90,000", "EUR"), ("80.000 - 90.000 €", "EUR"),
                               ("£80k-£90k", "GBP"), ("CA$80K – CA$90K", "CAD"),
                               ("$80,000 - $90,000 CAD", "CAD"),
                               ("$80,000 - $90,000 per year (CAD)", "CAD")):
            with self.subTest(text):
                self.assertEqual(self.ranges(text), [(80000, 90000, currency, "year")])

    def test_single_amount_is_not_a_range(self):
        [pay] = parse_pay("Salary up to $90,000")
        self.assertFalse(pay.is_range)


if __name__ == "__main__":
    unittest.main()
