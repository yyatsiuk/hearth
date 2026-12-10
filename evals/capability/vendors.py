"""The two model vendors that write, check, read and grade tasks.

The protocol's second vendor was GPT through the Codex subscription, which hit its weekly
limit on 2026-12-08, before the Claude passes were graded, and the owner chose on 2026-12-10 to
continue with Grok through the Grok Build CLI. Claude stays the first vendor, so every
cross-vendor check still pairs Claude with a model from another company.
"""

FIRST = "claude"
SECOND = "grok"
PAIR = (FIRST, SECOND)
