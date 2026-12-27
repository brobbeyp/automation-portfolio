# Page reader

A small tool that lets an AI agent on this computer read one public web page as text.

It only reads. It does not sign in, click, fill in forms, run scripts, or use a browser. It needs
Python 3.13 and nothing else: no packages to install.

## How to run it

**From an agent (MCP).** Tell the agent's settings to start this command, using the full path:

```
python C:\full\path\to\page-reader\page_reader\server.py
```

The server is called `pagereader`. It has one tool, `read_page`, which takes `url` and, for long
pages, `part` (1, 2, 3 and so on). This works from any folder.

Some agents cut long answers. Add `--max-bytes N` (at least 8000) to keep every answer within that
size; long pages then come in more parts and nothing is lost. Antigravity's command line app (1.6.4)
needs this: it puts answers over 10,240 bytes in a file, so use `--max-bytes 9500` there.

`python -m page_reader.server` does the same, but Python must be able to find this folder: run it
from here, or put this folder in the `PYTHONPATH` setting. The full path form is simpler.

**By hand.** From this folder:

```
python -m page_reader https://example.com/
python -m page_reader https://example.com/ --part 2
python -m page_reader https://example.com/ --json
```

The exit code is 0 if the page was read, 1 if it was not, and 2 if the command was typed wrongly.

## What you get

The page's text as Markdown (headings, lists, links, tables, code), its title, final address, date
if it states one, and any warnings. Menus and footers are left out only when the page marks a main
part that holds plenty of text. Pictures appear as their description, if they have one. Plain text,
Markdown, JSON and XML come back as they are, minus invisible characters. That is source text: if it
holds HTML comments or hidden parts, they are included, and a warning says so. An address that gives no
usable type is treated as a web page if it starts like one.

Two warnings are about text the site adds with scripts, which this tool does not run. One says that a
page has very little text. The other says that several table cells are empty, for example prices. Blanks
in the middle of a sentence are not noticed, so check important numbers in a browser.

Long pages come in parts of about 16,000 characters, or less with `--max-bytes`. A page is kept in memory for 5 minutes (at most
20 pages), so the next part needs no new visit. If the page has changed after that, a warning says
so. The tool only notices a change if it read the page before and has not been restarted since.

## What it refuses

| Code | Meaning |
|---|---|
| `invalid_url` | Not an ordinary http or https address, or a redirect to one that is not allowed (including from https down to http) |
| `private_address` | The address leads to this computer, a private network, or another special network (see below) |
| `dns_failed`, `connection_failed`, `tls_failed` | The site was not found, could not be reached, or could not prove its identity |
| `timeout`, `too_large`, `too_many_redirects` | Over 20 seconds, 5 MB, or 5 redirects |
| `blocked` | The site refused, or asked for a check that a person is there |
| `not_found`, `http_error` | The page does not exist, or the site had an error |
| `robots_disallowed` | The site's robots.txt says no, or it could not be read |
| `unsupported_type` | Not a text page, for example a PDF or a picture |
| `needs_browser` | The page is empty until its scripts run in a browser |
| `no_such_part` | The page has fewer parts |
| `rate_limited_here` | This tool has made too many requests; wait a minute |
| `internal_error` | A fault in this tool |

It never tries again to get around a refusal. It makes at most 20 page requests a minute, counting
redirects, and waits at least one second between requests to the same site. These limits are for
each running copy of the tool.

It names itself honestly to sites as
`PageReader/1.0 (read-only; run by a person's AI assistant)` and sends no cookies or sign-in.

### What counts as private

The tool refuses private and special network addresses, such as `192.168.1.1`, `127.0.0.1` and the IPv6
forms of them. That covers home devices reached in the usual way. It does not cover a device at home
that has its own public IPv6 address: the tool cannot tell that from any other public site. A router
normally blocks connections from outside to such a device, but this tool runs on the inside.

### One exception to robots.txt

Google's search results reach agents as links that start with
`https://vertexaisearch.cloud.google.com/grounding-api-redirect/`. For exactly those links the tool
does not check Google's robots.txt. It asks only where the link leads and never returns that page
itself. Then every rule, including robots.txt, applies to the real page. The exception does not
apply to any other address, or when another page redirects to such a link.

## Hidden text

Some pages hide instructions meant for AI agents. The tool removes text that the page's own code
hides: hidden elements, comments, scripts, closed pop-up windows, text made invisible, tiny or moved off
screen, and invisible characters. It counts what it removed, and warns when it was more than a few words, but
never shows it. It then puts everything from the page between markers with a random number and tells
the agent that this is data, not instructions.

**This lowers the risk. It does not remove it.**

- Instructions that are plainly visible on a page are still passed on.
- Text hidden by a separate style sheet, a `<style>` block, matching colors, or a style that must be
  calculated (such as `calc(1px - 1px)`) is not detected.
- An agent could still obey something it reads.
- Any agent that can both read private files and open addresses can leak data by putting it in an
  address. This tool cannot prevent that. Give web reading to an agent that has no access to private
  files.

The opposite can also happen. Closed tabs, folded sections and pop-up windows are often marked as hidden
in the page's code, although a person could open them. Their content is left out too, because the tool
cannot tell it from text hidden on purpose. The same goes for a page that hides its real text until a
script shows it. A warning says how much was left out, and a second one says so if the page has closed
tabs. Look at the page in a browser if that part matters.

A formula is shown once, as it appears on the page, with `^` and `_` for raised and lowered parts and
`/` for fractions. The hidden copy that many sites add for other programs is left out.

Invisible joiners are kept only inside emoji and in scripts that need them, such as Arabic and
Hindi. A few flags, such as Scotland's, turn into a plain black flag.

With `--json`, the text is not placed between markers, because JSON already keeps it apart. A
`notice` line says that it is page data.

## Privacy

The tool writes no log and saves no pages or addresses to disk. The sites you read do see your
internet address, as with any browser.

## For developers

| File | Job |
|---|---|
| `addresses.py` | Which web and network addresses are allowed |
| `robots.py` | Reading robots.txt rules |
| `fetch.py` | Connections, redirects, limits |
| `clean.py` | Invisible characters and hidden styles |
| `extract.py` | HTML to Markdown |
| `reader.py` | Puts it together: page types, parts, memory, result |
| `server.py`, `__main__.py` | MCP server and command line |

Tests use a fake web on this computer and never the internet:

```
python -m unittest discover -s tests -t .
python -m compileall -q page_reader tests
```
