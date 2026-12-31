# Ticket Review Workflow

A Python learning project that explores how software and AI can help review support incidents. It has two separate paths, so simple rules can be compared with recommendations from an AI model.

**What this demonstrates:** connecting Python functions into a workflow, using an AI API, and checking data each time it passes from one part to the next. The project uses fictional incidents and a simplified policy.

## How it works

![Diagram: two ways to review a support ticket. Path 1 uses Python rules to read API data, build a ticket, check it, and label it. Path 2 asks an AI model, reads the answer, checks that its evidence is an exact quote, and shows the review.](../../docs/assets/ticket-review-flow.svg)

| Part | File |
|---|---|
| Confirms an API response is JSON | `content_type_check.py` |
| Turns an API record into a ticket | `post_adapter.py` |
| Checks ticket fields and repeated IDs, then labels each ticket | `session_07.py` |
| Asks the model for a review and reads its answer | `review_workflow.py` |
| Checks the recommendation and the quoted evidence | `review_validator.py` |

The live AI request has a time limit and no automatic retries.

## Setup and checks

Verified on Python 3.13.5. From this directory:

    python -m venv .venv
    # Activate .venv with the command for your shell.
    python -m pip install -r requirements.txt
    python run_checks.py

The checks make no AI requests and fetch no web pages. Seven of the eight need only the standard library. The parsing check also needs the OpenAI package, because the module it tests imports it.

## Optional demonstrations

**AI review, offline.** `python review_workflow.py` runs with a fixed sample answer.

**AI review, live.** In `run_review`, set `text = request_review_text(message, load_review_prompt())` to send real requests to an OpenAI model. Set `OPENAI_API_KEY` privately in your environment, and check the model and its cost first. No paid requests were run for this portfolio copy.

**Ticket labels.** Create a `tickets.json` file with fictional tickets:

    [{"id":"DEMO-1","message":"Network outage"}]

Then `python session_07.py` writes `ticket_report.json`. It refuses to overwrite an existing report.

**Public sample API.** `python http_practice.py` fetches one record from a public test service. It was not run for this portfolio copy.

**A test that fails on purpose.** `test_review_evaluation.py` shows how wrong answers are reported. It may print ERROR or FAIL by design, so `run_checks.py` leaves it out.

## Known limits

- Looking for one exact word is a learning exercise, not a real incident policy.
- Empty messages are labeled invalid.
- A matching quote does not prove the model's reasoning is right.
- The checks do not fully enforce the policy's rule about follow-up questions.
- Only one style of formatted JSON answer is supported.
- It has not been deployed and is not meant for production use.

The Python source files are unchanged from my learning project. The check runner, dependency list, and this README were added for the portfolio.

## More detail

- [Review workflow and evaluator instructions](EVALUATOR_RUN.md)
- [Source-honesty grader instructions](SOURCE_HONESTY_RUN.md)
