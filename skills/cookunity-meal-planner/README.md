# CookUnity Meal Planner

An AI assistant skill built on the [Authenticated Web Workflow](../authenticated-web-workflow/README.md) to handle a recurring weekly task: picking meals from a changing menu while respecting personal preferences and budget limits.

## What it does
- **Evidence-based recommendations:** combines confirmed likes, dislikes, and recent order history rather than guessing preferences.
- **Real-world edge cases:** accounts for rotating menus, repeated dishes, premium surcharges, and items already sitting in the cart.
- **Safe handoff:** reconciles the cart and verifies that the final selection matches what the user approved before handing control back for checkout.

**What this demonstrates:** designing personalized AI workflows, separating confirmed user feedback from assumptions, handling dynamic web pages, and verifying final state before a user-confirmed transaction.

*Note: This is an instruction-based skill with supporting reference guides for preference intake, profiles, and browser steps. It requires compatible browser tools and an authenticated account.*

[Read the full skill](SKILL.md) · [Browse the supporting guides](references/)
