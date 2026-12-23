# Security

Tandem clicks and types on your Mac on behalf of an AI, so safety bugs matter more than most.

## Reporting a problem

Please report it privately: on GitHub, open the repository's **Security** tab and choose
**Report a vulnerability**. Don't open a public issue. Include what you did, what happened, and
your macOS version and AI provider. Leave out private data, keys and unredacted logs.

We will answer as soon as we can and say what we will do about it. Tandem is a small project
without a bug bounty.

## What counts

- A way to send, post, pay or delete without the countdown or the explicit yes, or to make a
  paused countdown act on its own.
- Text on a web page or in a document that makes Tandem do something the user did not ask for
  (prompt injection).
- Keys, tokens, audio or screen contents going anywhere other than the AI and speech provider
  the user chose.
- The MCP server acting without the user's confirmation where one is required.

## Known limits

Tandem decides what is risky from the names of buttons and fields, so an oddly named button can
slip past. Resistance to prompt injection has not been tested. Don't use Tandem for banking, and
don't leave it working unattended.
