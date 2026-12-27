"""Shared test tools. No test may touch the network."""

import contextlib
import io
import json
import socket
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

from job_finder import cli, config, net
from job_finder.sources import Company, Job

GITLAB = Company(name="gitlab", system="greenhouse", slug="gitlab")
OPENAI = Company(name="openai", system="ashby", slug="openai")
PALANTIR = Company(name="palantir", system="lever", slug="palantir")
NVIDIA = Company(name="nvidia", system="workday", host="nvidia.wd5.myworkdayjobs.com",
                 tenant="nvidia", site="Careers")

GOOD_TEXT = ("You need 2+ years of experience with Python.\n"
             "The salary range is $80,000 - $90,000 per year.")


def make_job(**changes):
    values = dict(company="x", system="greenhouse", id="1", title="Python Developer",
                  url="https://example.com/1", locations=["Remote, US"], description=GOOD_TEXT)
    return Job(**(values | changes))


def make_profile(**changes):
    values = dict(
        title_include=["developer", "engineer"], title_exclude=["senior", "lead"],
        review_areas=["Springfield, IL"], minimum_pay=60000, currency="USD", max_years=3,
        known_languages=["Python"], other_languages=["Java", "JavaScript", "C", "C++", "C#", "Go"],
        dealbreakers=["on-call"], dealbreaker_exceptions=["no on-call"],
        labels={}, preferred={"python": 3, "sql": 1}, workday_search=["python"],
    )
    return config.Profile(**(values | changes))


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://x", status, "error", headers, io.BytesIO(b"{}"))


class OfflineTest(unittest.TestCase):
    """Replaces the one function that sends requests, and blocks all sockets.

    Give answers with self.answers["part of the URL"] = data, exception, or
    function(request). The longest matching part wins; no match is HTTP 404.
    """

    def setUp(self):
        self.answers = {}
        self.requests = []
        self.sleeps = []
        for patch in (mock.patch.object(net, "_open", self._answer),
                      mock.patch("time.sleep", self.sleeps.append),
                      mock.patch.object(socket.socket, "connect", self._blocked)):
            patch.start()
            self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def _blocked(self, *_):
        raise AssertionError("a test tried to use the network")

    def _answer(self, request):
        self.requests.append(request)
        fits = [part for part in self.answers if part in request.full_url]
        answer = self.answers[max(fits, key=len)] if fits else http_error(404)
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    def write(self, name, text):
        path = self.folder / name
        path.write_bytes(text.encode("utf-8"))
        return str(path)

    def run_cli(self, *arguments):
        """Return (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(arguments))
        return code, out.getvalue(), err.getvalue()


# --- Small feeds with the shapes of the real ones ---

def greenhouse_job(**changes):
    job = {
        "id": 101, "title": "Python Developer",
        "absolute_url": "https://job-boards.greenhouse.io/gitlab/jobs/101",
        "location": {"name": "Remote, Canada; Remote, US"},
        "updated_at": "2026-12-20T10:00:00-05:00", "first_published": "2026-12-01T10:00:00-05:00",
        "content": "&lt;p&gt;R&amp;amp;D team.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;2+ years of experience"
                   "&lt;/li&gt;&lt;/ul&gt;&lt;div&gt;Annual Salary Range&lt;/div&gt;&lt;span&gt;$80,000&lt;/span&gt;&lt;span&gt;&amp;mdash;"
                   "&lt;/span&gt;&lt;span&gt;$90,000 USD&lt;/span&gt;",
        "departments": [], "offices": [],
    }
    return job | changes


def ashby_job(**changes):
    job = {
        "id": "aaaaaaaa-0000-4000-8000-000000000001", "title": "Software Engineer", "employmentType": "FullTime",
        "location": "San Francisco", "secondaryLocations": [], "isListed": True, "isRemote": True,
        "publishedAt": "2026-12-02T10:00:00.000+00:00", "workplaceType": "Hybrid",
        "address": {"postalAddress": {"addressCountry": "United States"}},
        "jobUrl": "https://jobs.ashbyhq.com/openai/aaaaaaaa-0000-4000-8000-000000000001", "descriptionPlain": "Write Python.",
        "compensation": {"compensationTierSummary": "$207K – $285K • Offers Equity",
                         "scrapeableCompensationSalarySummary": "$207K - $285K"},
    }
    return job | changes


def lever_job(**changes):
    job = {
        "id": "bbbbbbbb-0000-4000-8000-000000000001", "text": "Software Engineer", "country": "US", "workplaceType": "remote",
        "categories": {"location": "New York, NY", "allLocations": ["New York, NY"]},
        "createdAt": 1764633600000, "hostedUrl": "https://jobs.lever.co/palantir/bbbbbbbb-0000-4000-8000-000000000001",
        "descriptionPlain": "About the job.", "additionalPlain": "The end.",
        "lists": [{"text": "What we require", "content": "<li>2+ years of experience</li>"}],
    }
    return job | changes


def workday_page(numbers, total):
    return {"total": total, "jobPostings": [
        {"title": f"Developer {n}", "externalPath": f"/job/US-Remote/Developer_{n}",
         "locationsText": "2 Locations", "postedOn": "Posted Today", "bulletFields": []}
        for n in numbers]}


def workday_detail(**changes):
    info = {
        "title": "Developer", "jobDescription": "<p>2+ years of experience</p>",
        "location": "US, CA, Santa Clara", "additionalLocations": ["US, Remote"],
        "startDate": "2026-12-03", "country": {"descriptor": "United States of America"},
        "canApply": True, "posted": True,
    }
    return {"jobPostingInfo": info | changes}
