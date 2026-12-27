import json
import unittest

from helpers import (GITLAB, GOOD_TEXT, NVIDIA, OPENAI, PALANTIR, OfflineTest, ashby_job,
                     greenhouse_job, http_error, lever_job, make_profile, workday_detail,
                     workday_page)
from job_finder import net, sources
from job_finder.filters import MATCH, REJECTED, REVIEW, decide


class SimpleFeeds(OfflineTest):
    def read(self, company, data):
        self.answers["https://"] = data
        return sources.read_feed(company)

    def test_greenhouse(self):
        job = self.read(GITLAB, {"jobs": [greenhouse_job()]}).jobs[0]
        self.assertEqual(job.id, "101")
        self.assertEqual(job.locations, ["Remote, Canada", "Remote, US"])
        self.assertEqual(job.posted, "2026-12-01")
        self.assertEqual(job.description, "R&D team.\n2+ years of experience\nAnnual Salary Range\n$80,000—$90,000 USD")

    def test_greenhouse_pay_fields(self):
        self.answers["pay_transparency"] = {"pay_input_ranges": [
            {"min_cents": 8000000, "max_cents": 9000000, "currency_type": "USD",
             "title": "Annual Salary"}, {"min_cents": None}, "odd"]}
        job = sources.parse_greenhouse(greenhouse_job(), GITLAB)
        [pay] = sources.fetch_greenhouse_pay(job, GITLAB)
        self.assertEqual((pay.low, pay.high, pay.currency, pay.period), (80000, 90000, "USD", "year"))

    def test_ashby_workplace_type_beats_is_remote(self):
        job = self.read(OPENAI, {"jobs": [ashby_job()]}).jobs[0]
        self.assertEqual(job.workplace, "hybrid")
        self.assertEqual(job.locations, ["San Francisco, United States"])
        self.assertEqual((job.pay[0].low, job.pay[0].high), (207000, 285000))

    def test_ashby_is_remote_counts_without_workplace_type(self):
        job = self.read(OPENAI, {"jobs": [ashby_job(workplaceType=None)]}).jobs[0]
        self.assertEqual(job.workplace, "remote")

    def test_ashby_skips_unlisted(self):
        feed = self.read(OPENAI, {"jobs": [ashby_job(isListed=False), ashby_job()]})
        self.assertEqual((len(feed.jobs), feed.in_feed), (1, 1))

    def test_lever_includes_requirements(self):
        job = self.read(PALANTIR, [lever_job()]).jobs[0]
        self.assertEqual(job.workplace, "remote")
        self.assertEqual(job.posted, "2025-12-02")
        self.assertIn("What we require\n2+ years of experience", job.description)

    def test_lever_salary_range(self):
        salary = {"min": 80000, "max": 90000, "currency": "USD", "interval": "per-year-salary"}
        job = self.read(PALANTIR, [lever_job(salaryRange=salary)]).jobs[0]
        self.assertEqual((job.pay[0].high, job.pay[0].period), (90000, "year"))
        job = self.read(PALANTIR, [lever_job(salaryRange={"min": "x"})]).jobs[0]
        self.assertEqual(job.pay, [])

    def test_bad_jobs_are_skipped_and_counted(self):
        feed = self.read(GITLAB, {"jobs": [greenhouse_job(), {"id": 5}, None, "text"]})
        self.assertEqual((len(feed.jobs), feed.skipped), (1, 3))

    def test_odd_optional_fields_do_not_lose_the_job(self):
        odd = greenhouse_job(location=None, content=7, first_published="soon",
                             absolute_url="javascript:alert(1)")
        job = self.read(GITLAB, {"jobs": [odd]}).jobs[0]
        self.assertEqual((job.locations, job.description, job.posted, job.url), ([], "", "", ""))

    def test_wrong_shape_is_an_error_not_an_empty_feed(self):
        for company, data in ((GITLAB, []), (OPENAI, {"error": "x"}), (PALANTIR, {"ok": False})):
            with self.subTest(company.name), self.assertRaises(net.FetchError):
                self.read(company, data)


    def test_a_feed_without_one_readable_job_is_a_failure(self):
        with self.assertRaisesRegex(net.FetchError, "none of the 2 jobs"):
            self.read(GITLAB, {"jobs": [{"id": 5}, None]})
        self.assertTrue(self.read(GITLAB, {"jobs": [greenhouse_job(), None]}).incomplete)
        self.assertFalse(self.read(GITLAB, {"jobs": []}).incomplete)

    def test_ashby_secondary_locations(self):
        second = [{"location": "Toronto", "address": {"postalAddress": {"addressCountry": "CA"}}},
                  {"location": "Dublin", "address": {"addressCountry": "Ireland"}}, "odd"]
        job = self.read(OPENAI, {"jobs": [ashby_job(secondaryLocations=second)]}).jobs[0]
        self.assertEqual(job.locations, ["San Francisco, United States", "Toronto, Canada",
                                         "Dublin, Ireland"])

    def test_pay_that_cannot_be_read_is_not_called_missing(self):
        for summary in ("$120K", "$1M – $1.2M"):
            with self.subTest(summary):
                pay = {"compensationTierSummary": summary}
                job = self.read(OPENAI, {"jobs": [ashby_job(compensation=pay)]}).jobs[0]
                flags = decide(job, make_profile()).flags
                self.assertIn(f'pay unclear, cannot read the range: "{summary}"', flags)
                self.assertNotIn("pay not stated", flags)
        job = self.read(PALANTIR, [lever_job(salaryRange={"min": "x"})]).jobs[0]
        self.assertIn("salaryRange that could not be read", job.pay_note)
        self.answers["pay_transparency"] = {"pay_input_ranges": [{"min_cents": "x"}]}
        job = sources.parse_greenhouse(greenhouse_job(), GITLAB)
        self.assertEqual(sources.fetch_greenhouse_pay(job, GITLAB), [])
        self.assertIn("pay_input_ranges that could not be read", job.pay_note)


class Country(OfflineTest):
    """The feed's own country beats a guess such as CA = California."""

    def lever(self, *locations, country):
        item = lever_job(country=country, descriptionPlain=GOOD_TEXT,
                         categories={"location": locations[0], "allLocations": list(locations)})
        return self.status(sources.parse_lever(item, PALANTIR))

    def status(self, job):
        return decide(job, make_profile()).status

    def test_lever(self):
        for location, country, status in (
            ("Toronto, CA", "CA", REJECTED), ("Perth, WA", "AU", REJECTED),
            ("Milan, MI", "IT", REJECTED), ("Austin, TX", "US", MATCH), ("Austin", "US", MATCH),
            ("Peru, IN", "US", MATCH), ("Toronto, CA", "XX", REVIEW), ("Remote, US", "CA", REVIEW),
            ("Toronto, Canada", "US", REVIEW), ("Austin, TX", "", MATCH),
        ):
            with self.subTest(location=location, country=country):
                self.assertEqual(self.lever(location, country=country), status)

    def test_one_country_for_several_places(self):
        self.assertEqual(self.lever("Toronto, CA", "Vancouver, CA", country="CA"), REVIEW)
        self.assertEqual(self.lever("Austin, TX", "Denver, CO", country="US"), MATCH)
        self.assertEqual(self.lever("Remote, US", "Remote, Canada", country="CA"), MATCH)

    def test_ashby_country_codes(self):
        for code, status in (("CA", REJECTED), ("Canada", REJECTED), ("US", MATCH), ("USA", MATCH)):
            with self.subTest(code):
                item = ashby_job(location="Toronto", workplaceType="Remote", descriptionPlain=GOOD_TEXT,
                                 address={"postalAddress": {"addressCountry": code}})
                self.assertEqual(self.status(sources.parse_ashby(item, OPENAI)), status)

    def test_workday(self):
        for first, others, status in (("Toronto, CA", [], REJECTED), ("Toronto, CA", ["Vancouver, CA"], REVIEW),
                                      ("Toronto, CA", ["US, Remote"], MATCH)):
            with self.subTest(first=first, others=others):
                item = {"externalPath": "/job/x/y", "title": "Python Developer"}
                job = sources.parse_workday_posting(item, NVIDIA)
                job.workplace = "remote"
                sources.add_workday_detail(job, workday_detail(
                    location=first, additionalLocations=others, jobDescription=GOOD_TEXT.replace("\n", "<br>"),
                    country={"descriptor": "Canada"}))
                self.assertEqual(self.status(job), status)


class Workday(OfflineTest):
    def serve(self, total):
        """A board with `total` jobs that has Workday's own traps."""
        def jobs(request):
            body = json.loads(request.data)
            if body["limit"] > 20:
                return http_error(400)
            offset = body["offset"]
            numbers = range(offset, min(offset + 20, total))
            return workday_page(numbers, total if offset == 0 else 0)
        self.answers["/Careers/jobs"] = jobs
        self.answers["/Careers/job/"] = workday_detail()

    def test_reads_all_pages_although_total_becomes_zero(self):
        self.serve(45)
        feed = sources.read_feed(NVIDIA)
        self.assertEqual((len(feed.jobs), feed.in_feed, feed.warnings), (45, 45, []))

    def test_details_replace_the_location_count(self):
        self.serve(1)
        job = sources.read_feed(NVIDIA).jobs[0]
        self.assertEqual(job.locations, ["US, CA, Santa Clara", "US, Remote"])
        self.assertEqual(job.posted, "2026-12-03")
        self.assertEqual(job.url,
                         "https://nvidia.wd5.myworkdayjobs.com/Careers/job/US-Remote/Developer_0")

    def test_caps_are_applied_and_reported(self):
        self.serve(1500)
        feed = sources.read_feed(NVIDIA, ["python"])
        self.assertEqual(len(feed.jobs), 100)
        details = [r for r in self.requests if "/job/" in r.full_url]
        self.assertEqual(len(details), 60)
        self.assertEqual(sum(job.problems == ["details not read"] for job in feed.jobs), 40)
        self.assertIn("first 100 of 1500 jobs (page cap)", feed.warnings[0])
        self.assertIn("at most 60 of 100", feed.warnings[1])
        self.assertFalse(feed.incomplete)

    def test_only_fitting_titles_cost_a_request(self):
        self.serve(5)
        feed = sources.read_feed(NVIDIA, wants_details=lambda title: title == "Developer 3")
        self.assertEqual(len(feed.jobs), 5)
        self.assertEqual(sum("/job/" in r.full_url for r in self.requests), 1)

    def test_two_searches_do_not_repeat_jobs(self):
        self.serve(5)
        self.assertEqual(len(sources.read_feed(NVIDIA, ["a", "b"]).jobs), 5)

    def test_failed_later_page_keeps_the_first(self):
        self.serve(45)
        jobs = self.answers["/Careers/jobs"]
        self.answers["/Careers/jobs"] = lambda request: (
            http_error(500) if json.loads(request.data)["offset"] else jobs(request))
        feed = sources.read_feed(NVIDIA)
        self.assertEqual(len(feed.jobs), 20)
        self.assertTrue(feed.incomplete)
        self.assertIn("page 2 failed", feed.warnings[0])

    def test_stops_asking_after_repeated_failures(self):
        self.serve(20)
        self.answers["/Careers/job/"] = lambda request: http_error(429)
        feed = sources.read_feed(NVIDIA)
        self.assertEqual(sum("/job/" in r.full_url for r in self.requests), 6)  # 3 jobs, 2 tries
        self.assertTrue(feed.incomplete)
        self.assertTrue(all(job.problems for job in feed.jobs))

    def test_job_closed_in_between_is_left_out(self):
        self.serve(2)
        self.answers["/job/US-Remote/Developer_0"] = http_error(404)
        feed = sources.read_feed(NVIDIA)
        self.assertEqual([job.title for job in feed.jobs], ["Developer 1"])
        self.assertIn("1 jobs closed", feed.warnings[0])

    def test_empty_page_before_the_end_is_reported(self):
        self.serve(20)
        self.answers["/Careers/jobs"] = lambda request: (
            workday_page([], 0) if json.loads(request.data)["offset"] else workday_page(range(20), 45))
        feed = sources.read_feed(NVIDIA)
        self.assertEqual((len(feed.jobs), feed.incomplete), (20, True))
        self.assertIn("page 2 was empty; read 20 of 45", feed.warnings[0])

    def test_every_detail_page_missing_is_reported(self):
        self.serve(3)
        self.answers["/Careers/job/"] = lambda request: http_error(404)
        feed = sources.read_feed(NVIDIA)
        self.assertEqual((feed.jobs, feed.incomplete), ([], True))
        self.assertIn("all 3 job pages answered HTTP 404", feed.warnings[0])

    def test_pauses_between_requests(self):
        self.serve(21)
        sources.read_feed(NVIDIA)
        self.assertEqual(self.sleeps, [3] * 22)  # before page 2 and before each of 21 details

    def test_job_that_takes_no_applications_is_flagged(self):
        self.serve(1)
        for change in ({"posted": False}, {"canApply": False}):
            self.answers["/Careers/job/"] = workday_detail(**change)
            job = sources.read_feed(NVIDIA).jobs[0]
            self.assertIn("does not accept applications", " ".join(job.problems))

    def test_unreadable_board_is_a_failure(self):
        self.answers["/Careers/jobs"] = {"total": 2, "jobPostings": [{"title": "x"}, None]}
        with self.assertRaisesRegex(net.FetchError, "none of the 2 jobs"):
            sources.read_feed(NVIDIA)

    def test_hostile_paths_are_skipped(self):
        page = workday_page([1, 2, 3], 3)
        page["jobPostings"][0]["externalPath"] = "/job/../../other"
        page["jobPostings"][1]["externalPath"] = "@evil.com/job"
        self.answers["/Careers/jobs"] = page
        self.answers["/Careers/job/"] = workday_detail()
        feed = sources.read_feed(NVIDIA)
        self.assertEqual((len(feed.jobs), feed.skipped), (1, 2))


if __name__ == "__main__":
    unittest.main()
