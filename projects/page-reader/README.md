# Page Reader

A Python tool that lets an AI agent read one public web page as clean text. It connects to agents through MCP, a standard way of giving them tools, and also works from the command line.

I wanted research help from more than one AI agent, but sites often blocked them, and controlling a browser was slow. In one test, a question that took 9 to 10 minutes with browser control took 84 seconds with this tool. That is a single question, not a benchmark.

**What this demonstrates:** giving agents a narrow, read-only tool with clear limits, treating web content as untrusted, and explaining what the safeguards do not cover. It uses only the Python standard library.

## How it works

![Diagram: an AI agent asks for a page. Page Reader checks the address, follows the site's rules, fetches within limits, and removes hidden text. The agent gets either a refusal with a reason or page text marked as data.](../../docs/assets/page-reader-flow.svg)

The text comes back as Markdown. The tool also limits how often it makes requests, and there is one narrow exception to the robots.txt check, described in the [usage guide](USAGE.md#one-exception-to-robotstxt). It does not sign in, run scripts, fill in forms, or work around a site that refuses.

## How it was built

I directed AI coding agents, which wrote the code. I had a second agent critique the design before anything was built, chose a small custom reader over the existing tool the lead agent recommended trying first, and approved the merge on the condition that it could be undone.

One agent built it, a separate agent checked it, and another addressed the findings. The checker made a page that kept the tool busy for over four minutes despite a 20-second limit, and page layouts that let hidden text through. All 11 findings were addressed. An option to split long pages was added later; it is tested but was not separately checked.

## Setup and checks

Needs Python 3.13 and no packages. From this directory:

    python -m page_reader https://example.com/

The tests use a fake web on the local computer, never the internet:

    python -m unittest discover -s tests -t .

The certificate and key in `tests/data` were made only for these tests and protect nothing.

## Known limits

It cannot read PDFs, pages that need a sign-in, or pages built by scripts. Removing hidden text lowers the risk of malicious instructions but does not remove it: visible instructions, and text hidden by a separate style sheet, still get through.

[Full usage guide, refusal codes, and safety details](USAGE.md)
