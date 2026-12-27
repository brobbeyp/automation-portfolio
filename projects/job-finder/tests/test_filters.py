import time
import unittest

from helpers import GOOD_TEXT, make_job, make_profile
from job_finder.filters import MATCH, REJECTED, REVIEW, decide, languages_in, title_rejections
from job_finder.pay import parse_pay

YEARS_TEXT = "The salary range is $80,000 - $90,000 per year.\n"


class FilterTest(unittest.TestCase):
    def check(self, status, words="", profile=None, **job):
        decision = decide(make_job(**job), profile or make_profile())
        everything = decision.rejections + decision.flags + decision.reasons + decision.notes
        self.assertEqual(decision.status, status, everything)
        self.assertIn(words, " | ".join(everything))
        return decision


class Status(FilterTest):
    def test_match_quotes_its_evidence(self):
        decision = self.check(MATCH, "$80,000 - $90,000")
        self.assertIn('US remote: location "Remote, US"', decision.reasons[0])
        self.assertIn("2+ years", " ".join(decision.reasons))

    def test_nothing_known_is_review(self):
        decision = self.check(REVIEW, locations=[], description="")
        self.assertIn("pay unknown: no description to read", decision.flags)
        self.assertIn("location unclear: none in the feed", decision.flags)

    def test_abroad_is_never_assumed(self):
        self.check(MATCH, "outside the US is not established")
        self.check(MATCH, "mentioned, read it", description=GOOD_TEXT + "\nYou can work from abroad.")

    def test_problems_with_the_data_prevent_a_match(self):
        self.check(REVIEW, "details not read", problems=["details not read"])
        self.check(REVIEW, "no link", url="")


class Labels(FilterTest):
    LABELS = {"Software": ["developer", "software engineer"], "AI": ["ai"], "Support": ["support engineer"]}

    def labels(self, title, **changes):
        return self.decide_with(title, **changes).labels

    def decide_with(self, title, **changes):
        return decide(make_job(title=title), make_profile(labels=self.LABELS, **changes))

    def test_a_title_gets_every_label_that_fits(self):
        self.assertEqual(self.labels("AI Software Engineer"), ["Software", "AI"])
        self.assertEqual(self.labels("Support Engineer"), ["Support"])
        self.assertEqual(self.labels("Maintenance Engineer"), [])

    def test_labels_never_change_the_decision(self):
        for title in ("Support Engineer", "Python Engineer", "Senior AI Engineer"):
            plain = decide(make_job(title=title), make_profile(labels={}))
            labelled = self.decide_with(title)
            self.assertEqual((plain.status, plain.flags, plain.rejections),
                             (labelled.status, labelled.flags, labelled.rejections))


class LongText(FilterTest):
    def test_very_long_text_is_cut_and_flagged(self):
        self.check(REVIEW, "only the first 50,000 characters", description=GOOD_TEXT + "\n" + "x " * 30000)

    def test_repeated_years_are_quick(self):
        start = time.perf_counter()
        decide(make_job(description="5 years " * 12500), make_profile())
        self.assertLess(time.perf_counter() - start, 5)  # it was over 25 seconds


class Location(FilterTest):
    def test_us_remote(self):
        for location in ("Remote, US", "Remote - United States", "US, Remote", "Remote (Texas)",
                         "Remote - San Francisco, CA", "Remote, US or Canada", "Remote, U.S."):
            with self.subTest(location):
                self.check(MATCH, locations=[location])

    def test_remote_elsewhere(self):
        for location in ("Remote, Netherlands", "Remote, EMEA", "Remote - Toronto, Canada"):
            with self.subTest(location):
                self.check(REJECTED, "outside the US", locations=[location])

    def test_remote_without_a_clear_country(self):
        for location in ("Remote", "Remote - North America", "Remote - Berlin, DE",
                         "Remote, outside the US", "Remote, Not US",
                         "Remote - anywhere but the US", "Remote, Georgia", "Remote (US time zones)"):
            with self.subTest(location):
                self.check(REVIEW, "remote country not stated", locations=[location])

    def test_hybrid_flagged_remote(self):
        self.check(REJECTED, "hybrid outside the listed areas",
                   locations=["San Francisco, United States"], workplace="hybrid")
        self.check(REVIEW, "both hybrid and remote", locations=["Remote, US"], workplace="hybrid")
        self.check(REVIEW, "both hybrid and remote", title="Python Developer (Hybrid)")
        self.check(REVIEW, "office time",
                   description=GOOD_TEXT + "\nThis is a hybrid role in Denver.")

    def test_one_good_location_is_enough(self):
        self.check(MATCH, locations=["Remote, Canada", "Remote, US"])
        self.check(REJECTED, locations=["Remote, Canada", "London, England"])
        self.check(REVIEW, locations=["Remote, Canada", "Remote"])

    def test_mode_in_the_title_must_stand_apart(self):
        for title, location in (
            ("Remote Sensing Engineer", "Boston, MA"), ("Remote Support Engineer", "Austin, TX"),
            ("Remote Access Developer", "Dallas, TX"), ("Hybrid Cloud Engineer", "Austin, TX"),
            ("Hybrid Mobile Developer (React Native)", "Seattle, WA"), ("Remote/Hybrid Developer", "Austin, TX"),
        ):
            with self.subTest(title):
                self.check(REVIEW, "remote or onsite not stated", title=title, locations=[location])
        for title in ("Developer (Remote)", "Developer - Remote", "Developer, Remote", "Remote - Developer",
                      "Developer (Remote, US)"):
            with self.subTest(title):
                self.check(MATCH, "US remote", title=title, locations=["Austin, TX"])
        for title in ("Developer (Hybrid)", "Developer - Hybrid"):
            with self.subTest(title):
                self.check(REJECTED, "hybrid outside", title=title, locations=["Austin, TX"])
        self.check(REVIEW, "title mentions hybrid", title="Hybrid Cloud Engineer")

    def test_text_against_remote(self):
        for text in ("This role is 100% on-site in Denver.", "Requires 3 days in the office each week",
                     "You will work from our Denver office three days a week.",
                     "This role is not available for remote work."):
            with self.subTest(text):
                self.check(REVIEW, "text mentions office time", description=GOOD_TEXT + "\n" + text)
        self.check(REVIEW, "remote or onsite not stated", locations=["Not remote, Denver, CO"])
        self.check(MATCH, description=GOOD_TEXT + "\nSkills in Microsoft Office and site reliability.")

    def test_town_named_like_a_country(self):
        for location in ("Peru, IN", "Malta, NY", "Lebanon, NH"):
            with self.subTest(location):
                self.check(REVIEW, "remote country not stated", locations=[location], workplace="remote")
        self.check(MATCH, locations=["Albuquerque, New Mexico"], workplace="remote")
        self.check(REJECTED, locations=["Pune, IN, India"], workplace="remote")

    def test_listed_area_goes_to_review(self):
        for location in ("Springfield, IL", "Springfield, Illinois, United States",
                         "US, IL, Springfield"):
            for workplace in ("hybrid", "onsite", ""):
                with self.subTest(location=location, workplace=workplace):
                    self.check(REVIEW, "listed area", locations=[location], workplace=workplace)

    def test_town_named_like_a_state(self):
        for location in ("New York, NY", "Washington, DC", "US, NY, New York"):
            with self.subTest(location):
                self.check(REJECTED, "onsite outside", locations=[location], workplace="onsite")

    def test_unclear_place_or_mode(self):
        self.check(REVIEW, "remote or onsite not stated", locations=["Denver, CO"])
        for location in ("United States", "2 Locations", "California", "Headquarters"):
            with self.subTest(location):
                self.check(REVIEW, "location unclear", locations=[location], workplace="onsite")


class PayRules(FilterTest):
    def pay(self, status, words, pay_text):
        self.check(status, words, description="2+ years of experience with Python.\n" + pay_text)

    def test_against_the_minimum(self):
        self.pay(MATCH, "pay:", "Salary: $60,000 - $70,000 per year")
        self.pay(REJECTED, "pay is below your minimum", "Salary: $40,000 - $59,000 per year")
        self.pay(REJECTED, "pay is below your minimum", "Salary: $40,000 - $50,000")
        self.pay(REVIEW, "pay starts below", "Salary: $50,000 - $70,000 per year")
        self.pay(REJECTED, "converted", "Pay: $15 - $20 per hour")
        self.pay(REVIEW, "pay starts below", "Salary: $40,000 - $50,000 in Ohio, $70,000 - $80,000 in Utah")

    def test_unclear_pay_is_never_rejected(self):
        self.pay(REVIEW, "pay not stated", "Competitive pay. $20M funding. 401k.")
        self.pay(REVIEW, "not in USD", "€20,000 - €30,000")
        self.pay(REVIEW, "pay unclear", "Salary: up to $40,000")
        self.pay(REVIEW, "pay unclear", "$1,000 - $2,000 per month")

    def test_money_that_is_not_called_pay_decides_nothing(self):
        for text in ("You will manage client portfolios worth $20,000 - $50,000",
                     "Student loan repayment of $20,000 - $40,000",
                     "Annual education benefit of $15,000 - $20,000",
                     "Our clients pay $30,000 - $40,000 per year for our software",
                     "Our clients pay $80,000 - $90,000 per year for our software",
                     "You will approve loans from $20,000 to $50,000", "$80,000 - $90,000",
                     "Compensation includes loan repayment of $20,000 - $40,000",
                     "Compensation:\nLoan repayment of $20,000 - $40,000",
                     "Compensation and benefits\n$20,000 - $40,000",
                     "Compensation\n$20,000 - $40,000 in loans you approve",
                     "The compensation software for our clients is $20,000 - $50,000",
                     "Our salary software costs companies from $20,000 to $40,000"):
            with self.subTest(text):
                self.pay(REVIEW, "does not call this pay", text)

    def test_money_that_is_called_pay(self):
        for text in ("The base salary range for this position is 80,000 USD – 90,000 USD.",
                     "The estimated salary range for this position is estimated to be $80,000 - $90,000/year.",
                     "United States Salary Range\n$80,000—$90,000 USD", "Pay range\n$80,000\n-\n$90,000",
                     "Pay: $80,000 - $90,000", "A salary of $80,000 to $90,000",
                     "$80,000 - $90,000 per year base salary"):
            with self.subTest(text):
                self.pay(MATCH, "pay:", text)

    def test_unreadable_pay_is_not_called_missing(self):
        self.pay(REVIEW, "cannot read the amount", "Salary: $1M – $1.2M")
        self.pay(REVIEW, "pay unclear", "Salary: $120K")

    def test_canadian_dollars(self):
        self.pay(REVIEW, "not in USD", "The salary range is $80,000 - $90,000 (Canadian dollars)")
        self.pay(REVIEW, "not in USD", "In Canada, the salary range is $80,000 - $90,000")

    def test_the_minimum_is_never_shown(self):
        profile = make_profile(minimum_pay=61234)
        for text in ("Salary: $40,000 - $50,000", "Salary: $50,000 - $70,000", "Salary: $70,000 - $80,000"):
            decision = decide(make_job(description=text), profile)
            self.assertNotRegex(repr(decision), "61,?234")

    def test_feed_fields_beat_text(self):
        self.check(REJECTED, "pay is below", pay=parse_pay("$30K - $40K"))


class Experience(FilterTest):
    def years(self, status, words, text):
        self.check(status, words, description=YEARS_TEXT + text)

    def test_required(self):
        for text in ("5+ years of experience", "At least five years of experience with Python",
                     "5-7 years of professional experience", "Minimum 5 (five) years experience",
                     "5+ years of experience in Python or SQL",
                     "5+ years of experience, including 2+ years with Python",
                     "We are looking for 5+ years of experience", "5+ years of experience required",
                     "Minimum 7 years of experience", "Requirements:\n- 5+ years of experience",
                     "Preferred: Python\n5+ years of experience",
                     "Bachelor's degree and 5+ years of experience", "Between 5 and 7 years of experience",
                     "Have 8+ years of hands-on experience leading projects", "3.5+ years of experience",
                     "Benefits:\nMinimum 5 years of experience required"):
            with self.subTest(text):
                self.years(REJECTED, "asks for more than 3 years", text)

    def test_within_the_limit(self):
        for text in ("Between 1 and 5 years of experience", "Between 2 and 5 years of experience",
                     "2-4 years of experience", "3+ years of experience",
                     "Up to 5 years of experience", "0 to 5 years of experience"):
            with self.subTest(text):
                self.years(MATCH, "within 3 years", text)

    def test_preferred_is_not_required(self):
        for text in ("5+ years of experience preferred", "Nice to have: 5+ years of experience",
                     "5+ years of experience is a plus", "Extra credit: 7+ years of experience",
                     "Pluses:\n7+ years of experience",
                     "Nice to have\nSQL\n5+ years of experience"):
            with self.subTest(text):
                self.years(REVIEW, "only preferred", text)
        self.years(REJECTED, "", "Nice to have:\nSQL\nRequirements:\n5+ years of experience")

    def test_unclear_is_review(self):
        for text in ("Our team has 20 years of combined experience",
                     "With 30 years of experience, we build chips",
                     "For over 30 years this company has made chips",
                     "A degree or 5+ years of experience",
                     "5+ years of experience, or 2+ years with a degree",
                     "5+ years of experience or equivalent education",
                     "5+ years of professional experience or a Master's degree",
                     "5+ years of experience or PhD", "5+ years of experience\nor a Master's degree",
                     "You will work with engineers with 10+ years of experience",
                     "Learn from a team with 20 years of experience",
                     "Acme has 25 years of experience serving clients",
                     "You don't need 5 years of experience", "Benefits:\n5+ years of experience",
                     "After 5 years of professional growth you get a sabbatical",
                     "Must be 18 years old and have 5+ years of experience"):
            with self.subTest(text):
                self.years(REVIEW, "years of experience unclear", text)

    def test_unclear_years_are_not_hidden_by_a_smaller_number(self):
        for text in ("5+ years of experience required, Python preferred",
                     "5+ years of professional experience (Master's degree preferred)",
                     "5+ relevant years of experience", "Twelve years of experience",
                     "Preferred: Python\n5+ years of experience or a degree",
                     "Nice to have:\n5+ years of experience required"):
            with self.subTest(text):
                self.years(REVIEW, "years of experience unclear",
                           "1+ years of experience with SQL\n" + text)

    def test_other_years_are_ignored(self):
        for text in ("", "Equity vests over 4 years", "You must be 18 years of age"):
            with self.subTest(text):
                self.years(REVIEW, "years of experience not stated", text)

    def test_junior_title(self):
        self.check(MATCH, "junior title", title="Junior Python Developer", description=YEARS_TEXT)


class Title(FilterTest):
    def test_whole_words(self):
        self.check(REJECTED, 'title has "senior"', title="Senior Python Developer")
        self.check(MATCH, title="Leadership Tools Developer")
        self.check(REJECTED, "none of the wanted words", title="Nurse")

    def test_languages(self):
        for title, rejected in (
            ("Java Developer", True), ("Developer, C++", True), ("Go Developer", True),
            ("Developer (Golang)", True), ("C Developer", True), ("Python/Java Developer", False),
            ("Go-to-Market Developer", False), ("Developer, Go To Market", False),
            ("Developer, Series C Startup", False), ("Developer", False),
        ):
            with self.subTest(title):
                self.assertEqual(bool(title_rejections(title, make_profile())), rejected)
        self.check(REVIEW, "title also names Java", title="Python/Java Developer")

    def test_names_that_contain_each_other(self):
        names = ["Java", "JavaScript", "C", "C++", "C#", "Go"]
        for text, expected in (
            ("JavaScript", ["JavaScript"]), ("C++ and C#", ["C++", "C#"]), ("Use C, daily", ["C"]),
            ("Go above and beyond. We go far.", []), ("services in Go", ["Go"]),
            ("Java, Go, or C", ["Java", "C", "Go"]),
        ):
            with self.subTest(text):
                self.assertEqual(set(languages_in(text, names)), set(expected))

    def test_text_with_only_other_languages(self):
        text = YEARS_TEXT + "2+ years of experience with Java"
        self.check(REVIEW, "names Java but no language you know", title="Developer", description=text)
        self.check(MATCH, title="Developer", description=text + " or Python")


class Dealbreakers(FilterTest):
    def test_phrase_is_flagged_with_a_quote(self):
        self.check(REVIEW, 'dealbreaker "on-call": "', description=GOOD_TEXT + "\nWeekly on-call duty.")

    def test_exception(self):
        self.check(MATCH, description=GOOD_TEXT + "\nThere is no on-call.")
        self.check(REVIEW, "on-call", description=GOOD_TEXT + "\nNo on-call at first. Later on-call.")

    def test_preferred_words(self):
        decision = self.check(MATCH, "preferred words: python, sql", description=GOOD_TEXT + "\nSQL")
        self.assertEqual(decision.weight, 4)


if __name__ == "__main__":
    unittest.main()
