"""LLM judges for value-only relation candidates.

The judge sees table and column names, types and comments. Example values are
sent only when the caller opts in, because a governance tool should not move
source data to a third party by default.
"""

from __future__ import annotations

import json

from .infer import Candidate, Verdict, describe
from .introspect import Table

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM = (
    "You review database schemas. Decide whether a column holds references to the primary key of "
    "another table, i.e. whether it is an undeclared foreign key. The values of the column are known "
    "to be contained in that key; the question is whether that is by meaning or by coincidence, "
    "for example small integers such as counts, ratings or flags that happen to fit an id range. "
    "Judge from names, types, comments and, when given, example values. Keep the reason to one sentence."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "related": {"type": "boolean"},
        "confidence": {"type": "number", "description": "0 to 1"},
        "reason": {"type": "string"},
    },
    "required": ["related", "confidence", "reason"],
    "additionalProperties": False,
}


def prompt(c: Candidate, child: Table, parent: Table, samples: list[str] | None) -> str:
    parts = [
        describe(child),
        describe(parent),
        f"Candidate: {c.child}.{c.column} -> {c.parent}.{c.parent_key}",
        f"{c.contained} of {c.distinct} distinct values of {c.child}.{c.column} exist in {c.parent}.{c.parent_key}.",
    ]
    if samples:
        parts.append(f"Example values of {c.child}.{c.column}: {', '.join(samples)}")
    parts.append(f"Is {c.child}.{c.column} a reference to {c.parent}?")
    return "\n\n".join(parts)


NO_CREDENTIALS = "no Anthropic credentials (run `ant auth login` or set ANTHROPIC_API_KEY), not judged"


class ClaudeJudge:
    """Judge with Claude through the official SDK. Needs `pip install governed-ontology[llm]`."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", client=None):
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - depends on the optional extra
                raise RuntimeError("install the llm extra: pip install 'governed-ontology[llm]'") from e
            client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.client = client
        self.model = model
        self.effort = effort

    def judge(self, c: Candidate, child: Table, parent: Table, samples: list[str] | None) -> Verdict:
        import anthropic

        name = f"claude:{self.model}"
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=2000,
                system=SYSTEM,
                messages=[{"role": "user", "content": prompt(c, child, parent, samples)}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": SCHEMA}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as e:
            # the SDK raises TypeError, not AuthenticationError, when no credentials are configured
            if "authentication method" not in str(e):
                raise
            return Verdict(False, 0.0, NO_CREDENTIALS, name, True)
        except anthropic.AuthenticationError:
            return Verdict(False, 0.0, NO_CREDENTIALS, name, True)
        except anthropic.RateLimitError:
            return Verdict(False, 0.0, "rate limited, not judged", name, True)
        except anthropic.APIStatusError as e:
            return Verdict(False, 0.0, f"API error {e.status_code}, not judged", name, True)
        except anthropic.APIConnectionError:
            return Verdict(False, 0.0, "network error, not judged", name, True)

        if response.stop_reason == "refusal":
            return Verdict(False, 0.0, "model declined, not judged", name, True)
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None or response.stop_reason == "max_tokens":
            return Verdict(False, 0.0, "no answer, not judged", name, True)
        try:
            data = json.loads(text)
            return Verdict(bool(data["related"]), max(0.0, min(1.0, float(data["confidence"]))),
                           str(data["reason"]), f"claude:{response.model}")
        except (ValueError, KeyError, TypeError):
            return Verdict(False, 0.0, "unreadable answer, not judged", name, True)
