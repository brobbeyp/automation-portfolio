# Job Finder

A Python command-line tool that searches employers' own public job feeds and sorts the openings against a personal profile. It came from a practical problem: AI-assisted job searches kept returning closed postings, dead links, and listing pages instead of real openings.

The tool reads four hiring systems directly (Greenhouse, Ashby, Lever, and Workday), so a result is in the employer's feed at the time of the search. Each job is sorted into MATCH, REVIEW, or REJECTED, with the evidence quoted from the posting. When pay, location, or experience is unclear, the job goes to REVIEW instead of being guessed at.

**What this demonstrates:** turning a real problem into a scoped tool, handling inconsistent data from several APIs, and reporting uncertainty honestly. It uses only the Python standard library.

## How it works

![Diagram: Job Finder reads employers' own job feeds, pulls out pay, location, and experience, compares each job with my profile, and sorts it into Match, Review, or Rejected.](../../docs/assets/job-finder-flow.svg)

It pauses between requests to services that limit them, and the results name any source that failed or was only partly read. It never applies, signs in, or sends personal data.

## How it was built

I directed AI coding agents, which wrote the code. I named the problem, approved the build and the merge, and shaped the features: for example, I asked for jobs outside my main goal to be labeled for review instead of hidden.

One agent built the first version, a separate agent checked it, and another fixed the findings. The checker tested made-up postings and found confident wrong answers, such as "Toronto, CA" read as California and "Hybrid Cloud Engineer" rejected as a hybrid job. It reported 17 problems; the fixes and new tests followed, with one known gap listed below. The labels were added afterward without a separate check.

## Setup and checks

Needs Python 3.13 and no packages. From this directory:

    copy companies.example.toml companies.toml
    copy profile.example.toml profile.toml
    python -m job_finder search

The tests run offline:

    python -m unittest discover -s tests

## Known limits

Greenhouse does not give a country, so a location such as "Toronto, CA" can still be misread there. Large Workday employers may be only partly read. The tool does not search Indeed, LinkedIn, or Glassdoor. A MATCH means the stated facts fit the profile, not that the job is a good choice.

[Full usage guide](USAGE.md)
