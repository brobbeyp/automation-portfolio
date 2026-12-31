# Daily Briefing

A small Python tool that reads a list of tasks from a JSON file, checks it for missing or broken data, and prints a short daily briefing sorted into deadlines, focus, and other tasks.

I wrote this one by hand in November 2026 while learning Python, with AI as a tutor and for small fixes.

**What this demonstrates:** reading and validating JSON, clear error messages, sorting rules that are easy to follow, and tests for normal and broken input. It uses only the Python standard library.

## How it works

1. Read the file and confirm it holds a list of tasks.
2. Confirm every task has the four required fields: `text`, `due_date`, `tags`, and `source`.
3. Sort each task into one group.
4. Print the briefing.

| If the task has | It goes under |
|---|---|
| A due date | Tasks with a deadline |
| No due date and the `#focus` tag | Today's Focus |
| Neither | Other tasks |

Broken JSON or a missing field stops the tool with a `ValueError`. For a missing field, the message names it.

## Run it

From this directory, with no packages to install:

    python run_assigner.py

This runs the built-in checks, then prints the briefing for `run_assigner_cases/testCase5.json`.

## Example

One task from that file:

```json
{
    "text": "Fourth task, routed to focus",
    "due_date": null,
    "tags": ["#focus"],
    "source": "daily-note.md"
}
```

The briefing for the whole file:

```
Hello, Peter! Today's tasks are as follows:
Tasks with a deadline: Third task, routed to deadline.
Today's Focus: Fourth task, routed to focus.
Other tasks: First task, routed to other. Second task, routed to other.
```

An empty list still gives a complete briefing:

```
Hello, Peter! Today's tasks are as follows:
Tasks with a deadline: None.
Today's Focus: None.
Other tasks: None.
```

## Known limits

The greeting uses my name, and the command always reads the sample file. It does not check that due dates are real dates, or compare them with today.
