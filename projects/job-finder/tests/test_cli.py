import json
import os
import subprocess
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from helpers import (GITLAB, NVIDIA, OfflineTest, ashby_job, greenhouse_job, http_error, lever_job,
                     make_profile, workday_detail, workday_page)
from job_finder import config, filters, search, sources

REPO = Path(__file__).resolve().parent.parent
EXAMPLE_COMPANIES = str(REPO / "companies.example.toml")
EXAMPLE_PROFILE = str(REPO / "profile.example.toml")
NVIDIA_URL = "https://nvidia.wd5.myworkdayjobs.com"


class CliTest(OfflineTest):
    def setUp(self):
        super().setUp()
        self.answers |= {
            "boards/gitlab/jobs": {"jobs": [greenhouse_job()]},
            "job-board/openai": {"jobs": [ashby_job()]},
            "postings/palantir": [lever_job()],
            "NVIDIAExternalCareerSite/jobs": workday_page([1], 1),
            "NVIDIAExternalCareerSite/job/": workday_detail(),
        }

    def search(self, *arguments):
        return self.run_cli("search", "--companies", EXAMPLE_COMPANIES,
                            "--profile", EXAMPLE_PROFILE, *arguments)


class Search(CliTest):
    def test_all_sources(self):
        code, out, _ = self.search()
        self.assertEqual(code, 0)
        self.assertIn("MATCH  Python Developer\n  Labels:   Software\n", out)
        self.assertIn("1 match, 2 review, 1 rejected", out)
        self.assertNotIn("REJECTED  ", out)
        self.assertLess(out.index("MATCH  "), out.index("REVIEW  "))
        self.assertIn("REJECTED  Software Engineer", self.search("--rejected")[1])

    def test_json_is_clean(self):
        self.answers["postings/palantir"] = http_error(500)
        code, out, err = self.search("--json", "--limit", "1")
        document = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual((document["shown"], document["available"]), (1, 2))
        self.assertEqual(document["jobs"][0]["status"], "MATCH")
        self.assertEqual(document["jobs"][0]["labels"], ["Software"])
        failed = [s["company"] for s in document["sources"] if s["status"] == "failed"]
        self.assertEqual(failed, ["palantir"])
        self.assertIn("palantir: FAILED", err)

    def test_partial_failure(self):
        self.answers["job-board/openai"] = ConnectionResetError("reset")
        self.answers["postings/palantir"] = http_error(404)
        code, out, _ = self.search()
        self.assertEqual(code, 1)
        self.assertIn("MATCH  Python Developer", out)
        self.assertIn("openai: FAILED: network error: reset", out)
        self.assertIn("palantir: FAILED: HTTP 404", out)

    def test_everything_failed(self):
        self.answers.clear()
        self.assertEqual(self.search()[0], 2)

    def test_a_bug_in_one_company_does_not_stop_the_others(self):
        with mock.patch.object(sources, "_read_workday", side_effect=ZeroDivisionError("oops")):
            code, out, _ = self.search()
        self.assertEqual(code, 1)
        self.assertIn("nvidia: FAILED: unexpected problem", out)

    def test_greenhouse_pay_lookup(self):
        job = greenhouse_job(content="2+ years of experience")
        self.answers["boards/gitlab/jobs"] = {"jobs": [job, greenhouse_job(id=5, title="Nurse")]}
        self.answers["jobs/101?pay_transparency"] = job | {"pay_input_ranges": [
            {"min_cents": 8000000, "max_cents": 9000000, "currency_type": "USD", "title": "Annual"}]}
        _, out, _ = self.search("--company", "GitLab")
        self.assertIn("USD 80,000–90,000 per year", out)
        self.assertEqual(len(self.requests), 2)  # nothing asked for the rejected job
        self.answers["jobs/101?pay_transparency"] = http_error(500)
        code, out, _ = self.search("--company", "gitlab")
        self.assertEqual(code, 1)
        self.assertIn("pay lookup failed", out)

    def test_order_by_weight_then_date(self):
        text = "&lt;p&gt;{}&lt;/p&gt;"
        self.answers["boards/gitlab/jobs"] = {"jobs": [
            greenhouse_job(id=1, title="Old Developer", content=text.format("x")),
            greenhouse_job(id=2, title="New Developer", content=text.format("x"),
                           first_published="2026-12-09T00:00:00Z"),
            greenhouse_job(id=3, title="Undated Developer", content="x", first_published=None),
            greenhouse_job(id=4, title="Python Developer", content="x",
                           first_published="2020-01-01T00:00:00Z")]}
        document = json.loads(self.search("--json", "--company", "gitlab")[1])
        self.assertEqual([job["id"] for job in document["jobs"]], ["4", "2", "1", "3"])

    def test_bad_input(self):
        code, _, err = self.search("--company", "nobody")
        self.assertEqual(code, 2)
        self.assertIn("not in the company list: nobody", err)
        bad = self.write("profile.toml", "[title]\ninclud = ['x']\n")
        code, out, err = self.run_cli("search", "--profile", bad, "--json")
        self.assertEqual(code, 2)
        self.assertIn("unknown setting 'includ'", json.loads(out)["error"])

    def test_missing_files_say_how_to_copy(self):
        missing = str(self.folder / "profile.toml")
        code, out, err = self.run_cli("search", "--profile", missing)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("does not exist. Copy the example", err)
        self.assertIn("profile.example.toml", err)
        self.assertEqual(self.requests, [])

    def test_at_most_six_companies_at_once(self):
        busy, most, lock = 0, 0, threading.Lock()

        def work(_):
            nonlocal busy, most
            with lock:
                busy += 1
                most = max(most, busy)
            threading.Event().wait(0.03)
            with lock:
                busy -= 1
        search.for_each_company(work, range(20))
        self.assertEqual(most, 6)

    def test_companies_keep_their_order(self):
        self.assertEqual(search.for_each_company(lambda n: n * 2, range(20)), [n * 2 for n in range(20)])


    def test_unreadable_jobs_are_not_ok(self):
        self.answers["boards/gitlab/jobs"] = {"jobs": [greenhouse_job(), None]}
        code, out, _ = self.search("--company", "gitlab")
        self.assertEqual(code, 1)
        self.assertIn("gitlab: partial, 2 jobs in the feed, 1 unreadable jobs skipped", out)
        self.answers["boards/gitlab/jobs"] = {"jobs": [None]}
        code, out, _ = self.search("--company", "gitlab")
        self.assertEqual(code, 2)
        self.assertIn("gitlab: FAILED: none of the 1 jobs", out)

    def test_a_search_without_hits_is_not_an_empty_feed(self):
        self.answers["NVIDIAExternalCareerSite/jobs"] = workday_page([], 0)
        _, out, _ = self.search("--company", "nvidia")
        self.assertIn("nvidia: ok, 0 jobs found by the search terms", out)
        self.assertNotIn("0 jobs in the feed", out)
        document = json.loads(self.search("--json", "--company", "nvidia")[1])
        self.assertTrue(document["sources"][0]["searched"])

    def test_the_private_minimum_is_not_in_the_output(self):
        path = self.write("profile.toml", Path(EXAMPLE_PROFILE).read_text("utf-8").replace("50000", "87654"))
        for option in ("--rejected", "--json"):
            _, out, err = self.run_cli("search", "--companies", EXAMPLE_COMPANIES, "--profile", path, option)
            self.assertIn("pay starts below your minimum", out)
            self.assertNotRegex(out + err, "87,?654")

    def test_empty_title_list_is_refused(self):
        text = '[title]\ninclude = []\n[pay]\nminimum = 1\n[experience]\nmax_years = 1\n'
        code, _, err = self.run_cli("search", "--profile", self.write("profile.toml", text))
        self.assertEqual(code, 2)
        self.assertIn("[title] include needs at least one word", err)

    def test_example_titles_cover_word_forms(self):
        profile = config.load_profile(EXAMPLE_PROFILE)
        for title in ("Software Engineering Intern", "Software Engineers", "Data Analysts"):
            with self.subTest(title):
                self.assertEqual(filters.title_rejections(title, profile), [])


class SearchCompany(OfflineTest):
    def no_pay(self, count):
        self.answers["boards/gitlab/jobs"] = {"jobs": [
            greenhouse_job(id=n, content="2+ years of experience") for n in range(1, count + 1)]}

    def lookups(self):
        return sum("pay_transparency" in request.full_url for request in self.requests)

    def test_pay_lookup_cap(self):
        self.no_pay(70)
        self.answers["?pay_transparency=true"] = {"pay_input_ranges": []}
        report = search.search_company(GITLAB, make_profile())
        self.assertEqual(self.lookups(), 60)
        self.assertIn("only 60 of 70", report.warnings[0])
        flags = [result.decision.flags for result in report.results]
        self.assertEqual(flags[0], ["pay not stated"])
        self.assertIn("the feed's pay field was not read", flags[69][0])

    def test_pay_lookup_stops_after_three_failures(self):
        self.no_pay(10)
        self.answers["?pay_transparency=true"] = ConnectionResetError("reset")
        report = search.search_company(GITLAB, make_profile())
        self.assertEqual((self.lookups(), report.status), (3, "partial"))
        self.assertIn("failed for 3 jobs; stopped asking", report.warnings[0])
        self.assertIn("was not read", report.results[9].decision.flags[0])

    def workday(self, company, **profile):
        page = workday_page([1, 2, 3], 3)
        page["jobPostings"][0]["title"] = "Nurse"
        page["jobPostings"][1]["title"] = "Senior Developer"
        self.answers |= {"/Careers/jobs": page, "/Careers/job/": workday_detail()}
        search.search_company(company, make_profile(**profile))
        bodies = [json.loads(request.data) for request in self.requests if request.data]
        return [body["searchText"] for body in bodies]

    def test_company_search_terms_replace_those_of_the_profile(self):
        self.assertEqual(self.workday(replace(NVIDIA, search=["chips"])), ["chips"])
        self.requests.clear()
        self.assertEqual(self.workday(NVIDIA, workday_search=["python", "sql"]), ["python", "sql"])

    def test_details_only_for_titles_that_fit_the_profile(self):
        self.workday(NVIDIA)
        details = [request.full_url for request in self.requests if not request.data]
        self.assertEqual([url.rsplit("/", 1)[1] for url in details], ["Developer_3"])


class Check(CliTest):
    def test_open_and_not_listed(self):
        for url, answer in (
            ("https://job-boards.greenhouse.io/gitlab/jobs/101", "open"),
            ("https://boards.greenhouse.io/gitlab/jobs/101?gh_src=x", "open"),
            ("https://boards.greenhouse.io/gitlab/jobs/999", "not listed"),
            ("https://jobs.ashbyhq.com/openai/aaaaaaaa-0000-4000-8000-000000000001/application", "open"),
            ("https://jobs.ashbyhq.com/openai/aaaaaaaa-0000-4000-8000-000000000002", "not listed"),
            ("https://jobs.lever.co/palantir/bbbbbbbb-0000-4000-8000-000000000001/apply", "open"),
            ("https://jobs.lever.co/palantir/bbbbbbbb-0000-4000-8000-000000000002", "not listed"),
            (f"{NVIDIA_URL}/en-US/NVIDIAExternalCareerSite/job/US-Remote/Developer_1/apply", "open"),
        ):
            with self.subTest(url):
                code, out, _ = self.run_cli("check", url)
                self.assertEqual((code, out.split(":")[0]), (0, answer))

    def test_workday_not_listed_only_if_the_feed_works(self):
        url = f"{NVIDIA_URL}/NVIDIAExternalCareerSite/job/US-Remote/Developer_1"
        self.answers["NVIDIAExternalCareerSite/job/"] = http_error(404)
        self.assertTrue(self.run_cli("check", url)[1].startswith("not listed"))
        self.answers["NVIDIAExternalCareerSite/jobs"] = http_error(404)
        self.assertTrue(self.run_cli("check", url)[1].startswith("unknown"))

    def test_workday_posting_states(self):
        url = f"{NVIDIA_URL}/en-US/NVIDIAExternalCareerSite/details/US-Remote/Developer_1"
        for change, answer in (({}, "open: the job is in"), ({"posted": False}, "not listed: the feed says"),
                               ({"canApply": False}, "open: listed, but")):
            with self.subTest(answer):
                self.answers["NVIDIAExternalCareerSite/job/US-Remote/Developer_1"] = workday_detail(**change)
                self.assertIn(answer, self.run_cli("check", url)[1])
        self.answers["NVIDIAExternalCareerSite/job/US-Remote/Developer_1"] = {"jobPostingInfo": {}}
        self.assertTrue(self.run_cli("check", url)[1].startswith("unknown"))

    def test_punctuation_after_a_url(self):
        for end in (")", ".", ").", ","):
            with self.subTest(end):
                url = "https://job-boards.greenhouse.io/gitlab/jobs/101" + end
                self.assertTrue(self.run_cli("check", url)[1].startswith("open"))

    def test_ids_that_cannot_be_right_are_unknown(self):
        for url in ("https://jobs.ashbyhq.com/openai/application", "https://jobs.lever.co/palantir/apply",
                    "https://job-boards.greenhouse.io/gitlab/jobs/abc"):
            with self.subTest(url):
                code, out, _ = self.run_cli("check", url)
                self.assertEqual((code, out.split(":")[0]), (2, "unknown"))
        self.answers["boards/gitlab/jobs"] = {"jobs": [greenhouse_job(id=None)]}
        code, out, _ = self.run_cli("check", "https://job-boards.greenhouse.io/gitlab/jobs/101")
        self.assertEqual((code, out.split(":")[0]), (1, "unknown"))

    def test_failures_are_unknown(self):
        url = "https://jobs.lever.co/palantir/bbbbbbbb-0000-4000-8000-000000000001"
        for answer in (TimeoutError(), http_error(500), http_error(404), b"<html>", {"ok": False}):
            self.answers["postings/palantir"] = answer
            code, out, _ = self.run_cli("check", url)
            self.assertEqual((code, out.split(":")[0]), (1, "unknown"))

    def test_unsupported_urls(self):
        for url in ("https://example.com/jobs/1", "https://jobs.lever.co/palantir", "text"):
            code, out, _ = self.run_cli("check", url)
            self.assertEqual((code, out.split(":")[0]), (2, "unknown"))
        self.assertEqual(self.requests, [])


class Companies(CliTest):
    ONE = '# my list\r\n[[company]]\r\nname = "palantir"  # keep\r\nsystem = "lever"\r\nslug = "palantir"'

    def test_test(self):
        self.answers["postings/palantir"] = http_error(404)
        code, out, _ = self.run_cli("companies", "test", "--companies", EXAMPLE_COMPANIES)
        self.assertEqual(code, 1)
        self.assertIn("gitlab (greenhouse): ok, 1 jobs", out)
        self.assertIn("palantir (lever): FAILED: HTTP 404", out)

    def test_add_keeps_the_file(self):
        path = self.write("companies.toml", self.ONE)
        for url in ("https://job-boards.greenhouse.io/gitlab", "https://jobs.ashbyhq.com/openai/aaaaaaaa-0000-4000-8000-000000000001",
                    f"{NVIDIA_URL}/en-US/NVIDIAExternalCareerSite?q=x"):
            code, out, _ = self.run_cli("companies", "add", url, "--companies", path)
            self.assertEqual(code, 0, out)
        self.assertTrue(Path(path).read_bytes().startswith(self.ONE.encode() + b"\r\n"))
        companies = config.load_companies(path)
        self.assertEqual([c.name for c in companies], ["palantir", "gitlab", "openai", "nvidia"])
        self.assertEqual(companies[3].site, "NVIDIAExternalCareerSite")

    def test_no_duplicates(self):
        path = self.write("companies.toml", self.ONE)
        code, out, _ = self.run_cli("companies", "add", "https://jobs.lever.co/Palantir", "--companies", path)
        self.assertEqual((code, out), (0, "Already in the list: palantir\n"))
        self.assertEqual(Path(path).read_bytes(), self.ONE.encode())

    def test_same_name_on_another_system(self):
        path = self.write("companies.toml", self.ONE)
        self.answers["boards/palantir/jobs"] = {"jobs": []}
        self.run_cli("companies", "add", "https://job-boards.greenhouse.io/palantir", "--companies", path)
        names = [company.name for company in config.load_companies(path)]
        self.assertEqual(names, ["palantir", "palantir (greenhouse)"])

    def test_a_bad_entry_is_never_written(self):
        path = self.write("companies.toml", self.ONE)
        for company in (sources.Company("palantir", "lever", "palantir"), sources.Company("x", "lever", "a/b")):
            with self.subTest(company.name), self.assertRaises(config.ConfigError):
                config.add_company(company, path)
        self.assertEqual(Path(path).read_bytes(), self.ONE.encode())

    def test_feed_must_answer(self):
        path = self.write("companies.toml", self.ONE)
        code, _, err = self.run_cli("companies", "add", "https://jobs.lever.co/nobody", "--companies", path)
        self.assertEqual(code, 2)
        self.assertIn("Not added", err)
        self.assertEqual(Path(path).read_bytes(), self.ONE.encode())

    def test_hostile_urls(self):
        path = self.write("companies.toml", self.ONE)
        for url in ("http://jobs.lever.co/x", "https://jobs.lever.co.evil.com/x",
                    "https://jobs.lever.co@evil.com/x", "https://jobs.lever.co:99/x",
                    "https://evil.com/?u=jobs.lever.co/x", "https://jobs.lever.co/%2e%2e%2fx",
                    "https://jobs.lever.co/x%22%0a%5b%5bcompany%5d%5d", "https://jobs.lever.co/",
                    "https://x.myworkdayjobs.com.evil.com/site", "https://x.wd5.myworkdayjobs.com/a%2Fb",
                    "https://[bad", "file:///c:/x", "https://boards.greenhouse.io/embed/job_board?for=x"):
            with self.subTest(url):
                self.assertEqual(self.run_cli("companies", "add", url, "--companies", path)[0], 2)
        self.assertEqual(self.requests, [])
        self.assertEqual(Path(path).read_bytes(), self.ONE.encode())

    def test_bad_entries_are_refused(self):
        for text in ('[[company]]\nname="x"\nsystem="lever"\nslug="a/b"',
                     '[[company]]\nname="x"\nsystem="other"\nslug="a"',
                     '[[company]]\nname="x"\nsystem="lever"\nslug="a"\ntypo=1',
                     '[[company]]\nname="x"\nsystem="workday"\nhost="evil.com"\ntenant="a"\nsite="b"',
                     self.ONE + "\n" + self.ONE, "company = 3", "not toml"):
            with self.subTest(text):
                path = self.write("companies.toml", text)
                self.assertEqual(self.run_cli("companies", "test", "--companies", path)[0], 2)


class OtherFolder(OfflineTest):
    def run_there(self, *command, **extra):
        return subprocess.run([sys.executable, str(REPO / "job_finder"), *command], cwd=self.folder,
                              capture_output=True, timeout=60, **extra)

    def test_runs_as_a_folder(self):
        done = self.run_there("--help")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_paths_start_at_the_repo(self):
        # The profile is found in the repo; the missing file stops it before any request.
        done = self.run_there("search", "--profile", "profile.example.toml",
                              "--companies", "tests/no-such-file.toml")
        self.assertEqual(done.returncode, 2)
        self.assertIn(str(REPO), done.stderr.decode())
        self.assertNotIn("profile", done.stderr.decode().split("Copy")[0].split(str(REPO))[1])

    def test_output_is_utf8(self):
        done = self.run_there("search", "--json", "--companies", "é–\U0001f600.toml",
                              "--profile", "profile.example.toml",
                              env=os.environ | {"PYTHONIOENCODING": "cp1252"})
        self.assertIn("é–\U0001f600", json.loads(done.stdout.decode("utf-8"))["error"])


if __name__ == "__main__":
    unittest.main()
