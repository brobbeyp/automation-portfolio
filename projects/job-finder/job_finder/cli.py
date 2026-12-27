"""The command line: arguments, output and exit codes."""

import argparse
import json
import sys

from job_finder import config, links, net, sources
from job_finder.filters import MATCH, REJECTED, REVIEW
from job_finder.search import for_each_company, now, search, sort_results, test_company
from job_finder.text import clean_line

OK, SOME_FAILED, UNUSABLE = 0, 1, 2


def main(arguments=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    args = build_parser().parse_args(arguments)
    try:
        return args.run(args)
    except (config.ConfigError, links.LinkError) as error:
        print(f"Error: {error}", file=sys.stderr)
        if getattr(args, "json", False):
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return UNUSABLE


def build_parser():
    parser = argparse.ArgumentParser(
        prog="job_finder", description="Find jobs in employers' own public job feeds.",
        epilog="Exit codes: 0 ok, 1 some sources failed, 2 nothing usable or bad input.")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    find = commands.add_parser("search", help="list jobs that fit the profile")
    find.add_argument("--company", action="append", metavar="NAME",
                      help="only this company (can be repeated)")
    find.add_argument("--profile", metavar="FILE", help="default: profile.toml in the repo")
    _add_companies_option(find)
    find.add_argument("--json", action="store_true", help="print one JSON document")
    find.add_argument("--rejected", action="store_true", help="also show rejected jobs")
    find.add_argument("--limit", type=_positive, metavar="N", help="show at most N jobs")
    find.set_defaults(run=run_search)

    check = commands.add_parser("check", help="is this posting still listed?")
    check.add_argument("url")
    check.set_defaults(run=run_check)

    companies = commands.add_parser("companies", help="test or extend the company list")
    actions = companies.add_subparsers(required=True, metavar="ACTION")
    test = actions.add_parser("test", help="see which entries work")
    _add_companies_option(test)
    test.set_defaults(run=run_companies_test)
    add = actions.add_parser("add", help="add a company from its careers URL")
    add.add_argument("url")
    _add_companies_option(add)
    add.set_defaults(run=run_companies_add)
    return parser


def _add_companies_option(parser):
    parser.add_argument("--companies", metavar="FILE",
                        help="default: companies.toml in the repo; relative paths start there")


def _positive(text):
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


# --- search ---

def run_search(args):
    profile = config.load_profile(args.profile)
    companies = _choose(config.load_companies(args.companies), args.company)
    print(f"Reading {len(companies)} company feeds...", file=sys.stderr)
    reports = search(companies, profile)

    results = sort_results(reports)
    counts = {status: sum(result.decision.status == status for result in results)
              for status in (MATCH, REVIEW, REJECTED)}
    shown = [result for result in results if args.rejected or result.decision.status != REJECTED]
    available = len(shown)
    shown = shown[:args.limit]

    if args.json:
        document = {
            "generated_at": now(),
            "counts": {status.lower(): count for status, count in counts.items()},
            "available": available,
            "shown": len(shown),
            "sources": [_source_json(report) for report in reports],
            "jobs": [_job_json(result) for result in shown],
        }
        print(json.dumps(document, ensure_ascii=False, indent=2))
        _print_sources(reports, sys.stderr)
    else:
        for result in shown:
            _print_job(result)
        print(f"{counts[MATCH]} match, {counts[REVIEW]} review, {counts[REJECTED]} rejected; "
              f"showing {len(shown)} of {available}"
              + ("" if args.rejected else " (rejected jobs hidden, see --rejected)"))
        _print_sources(reports, sys.stdout)
    return _exit_code([report.status for report in reports])


def _choose(companies, names):
    if not companies:
        raise config.ConfigError("the company list is empty")
    if not names:
        return companies
    by_name = {company.name.casefold(): company for company in companies}
    unknown = [name for name in names if name.casefold() not in by_name]
    if unknown:
        raise config.ConfigError(f"not in the company list: {', '.join(unknown)}. "
                                 f"Known: {', '.join(company.name for company in companies)}")
    return list({name.casefold(): by_name[name.casefold()] for name in names}.values())


def _exit_code(statuses):
    if all(status == "failed" for status in statuses):
        return UNUSABLE
    return OK if all(status == "ok" for status in statuses) else SOME_FAILED


def _print_job(result):
    job, decision = result.job, result.decision
    print(f"{decision.status}  {job.title}")
    if decision.labels:
        print(f"  Labels:   {', '.join(decision.labels)}")
    print(f"  Company:  {job.company}")
    print(f"  Location: {'; '.join(job.locations) or 'not stated'}"
          + (f" ({job.workplace})" if job.workplace else ""))
    print(f"  Pay:      {_pay_text(decision)}")
    print(f"  Posted:   {job.posted or 'not stated'}")
    for mark, lines in (("x", decision.rejections), ("?", decision.flags),
                        ("+", decision.reasons), ("i", decision.notes)):
        for line in lines:
            print(f"  {mark} {line}")
    print(f"  Link:     {job.url or 'not in the feed'}")
    print(f"  Fetched:  {result.fetched_at}")
    print()


def _pay_text(decision):
    return "; ".join(pay.describe() for pay in decision.pay) or "not stated or not clear"


def _print_sources(reports, stream):
    print("Sources:", file=stream)
    for report in reports:
        name = report.company.name
        if report.status == "failed":
            print(f"  {name}: FAILED: {report.error}", file=stream)
            continue
        skipped = f", {report.skipped} unreadable jobs skipped" if report.skipped else ""
        count = (f"{report.in_feed} jobs found by the search terms (the largest result of one term)"
                 if report.searched else f"{report.in_feed} jobs in the feed")
        print(f"  {name}: {report.status}, {count}{skipped}", file=stream)
        for warning in report.warnings:
            print(f"    ! {warning}", file=stream)


def _source_json(report):
    return {
        "company": report.company.name,
        "system": report.company.system,
        "status": report.status,
        "error": report.error or None,
        "jobs_in_feed": None if report.status == "failed" else report.in_feed,
        "searched": report.searched,
        "skipped": report.skipped,
        "warnings": report.warnings,
    }


def _job_json(result):
    job, decision = result.job, result.decision
    return {
        "status": decision.status,
        "company": job.company,
        "system": job.system,
        "id": job.id,
        "title": job.title,
        "locations": job.locations,
        "workplace": job.workplace or None,
        "pay": _pay_text(decision) if decision.pay else None,
        "posted": job.posted or None,
        "labels": decision.labels,
        "weight": decision.weight,
        "rejections": decision.rejections,
        "flags": decision.flags,
        "reasons": decision.reasons,
        "notes": decision.notes,
        "url": job.url or None,
        "fetched_at": result.fetched_at,
    }


# --- check and companies ---

def run_check(args):
    answer, explanation, bad_url = links.check(args.url)
    print(f"{answer}: {clean_line(explanation)}")
    if bad_url:
        return UNUSABLE
    return SOME_FAILED if answer == links.UNKNOWN else OK


def run_companies_test(args):
    companies = _choose(config.load_companies(args.companies), None)
    results = for_each_company(test_company, companies)
    for company, count, error in results:
        print(f"{company.name} ({company.system}): " + (f"FAILED: {error}" if error else f"ok, {count} jobs"))
    return _exit_code(["failed" if error else "ok" for _, _, error in results])


def run_companies_add(args):
    company, _ = links.parse_url(args.url)
    known = config.load_companies(args.companies)
    for other in known:
        if other.feed_key() == company.feed_key():
            print(f"Already in the list: {other.name}")
            return OK
    if company.name.casefold() in {other.name.casefold() for other in known}:
        company.name = f"{company.name} ({company.site or company.system})"
    try:
        count = sources.count_jobs(company)
    except net.FetchError as error:
        print(f"Not added: the feed of {company.name} did not answer: {error}", file=sys.stderr)
        return UNUSABLE
    config.add_company(company, args.companies)
    print(f"Added {company.name} ({company.system}), {count} jobs in the feed")
    return OK
