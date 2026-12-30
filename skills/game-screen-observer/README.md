# Game Screen Observer

An AI assistant skill that provides brief, spoiler-safe commentary while someone plays a game—using individual screenshots while keeping the player completely in control.

## What it does
- **Verified visual context:** checks that each screenshot actually shows the game window before commenting, and stops cleanly when capture fails.
- **Bounded behavior:** limits screenshot frequency and retries, avoids unrelated on-screen content, and keeps commentary concise instead of streaming continuous video or audio.
- **Honest uncertainty:** clearly separates what is visible on screen from guesswork and avoids unwanted spoilers.

**What this demonstrates:** scoping AI interactions around real tool limitations, verifying inputs before responding, and designing guardrails for privacy and user control.

*Note: This is an instruction-based skill for an assistant with compatible screenshot tools. It does not capture continuous video or game audio.*

[Read the full skill](SKILL.md)
