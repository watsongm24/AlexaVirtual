"""
ai.py - Optional AI helpers powered by Claude.

BookNest works 100% without AI. If the `anthropic` package is installed and
you are signed in (`ant auth login`) or have ANTHROPIC_API_KEY set, two extra
features turn on:

  1. categorize()  - suggests a category for imported bank transactions.
  2. ask()         - answers plain-English questions about your numbers
                     ("What did I spend on software this year?").

Design rule (same as Slashbooks): CODE does the math, AI only suggests.
  - AI suggestions land in the review queue; a human confirms them.
  - For questions, we compute the reports in code first and hand Claude the
    finished numbers, so it never has to do arithmetic on raw data.
"""

import json

MODEL = "claude-opus-5-5"

try:
    import anthropic
    _client = anthropic.Anthropic()   # picks up ANTHROPIC_API_KEY or `ant auth login`
except Exception:                      # package missing or no credentials
    anthropic = None
    _client = None


def available() -> bool:
    return _client is not None


def _create(**kwargs):
    """One place that calls Claude.

    - `fallbacks="default"`: if Claude declines a request for safety reasons,
      the API automatically retries on a fallback model in the same call.
    - effort "low": categorizing and summarizing are simple tasks, so we ask
      for less thinking -> faster and cheaper.
    """
    response = _client.beta.messages.create(
        model=MODEL,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        **kwargs,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    # Responses may contain thinking blocks too; we only want the text.
    return next(b.text for b in response.content if b.type == "text")


def categorize(transactions, accounts):
    """Suggest an account for each transaction.

    transactions: [{"id": 12, "description": "AWS*BILLING", "amount": "-45.00"}, ...]
    accounts:     income/expense accounts from the ledger
    returns:      {transaction_id: account_id}
    """
    if not available():
        return {}
    account_list = "\n".join(f"{a['id']}: {a['name']} ({a['type']})" for a in accounts)
    prompt = (
        "You are helping a small business categorize bank transactions.\n"
        "Negative amounts are money spent (use an expense account); positive "
        "amounts are money received (use an income account).\n"
        "If you are unsure, use the Uncategorized account.\n\n"
        f"Accounts (id: name):\n{account_list}\n\n"
        f"Transactions:\n{json.dumps(transactions, indent=1)}"
    )
    text = _create(
        max_tokens=16000,
        output_config={
            "effort": "low",
            # Structured outputs: the reply is GUARANTEED to match this schema,
            # so json.loads() below can't fail on malformed JSON.
            "format": {
                "type": "json_schema",
                "schema": {
                    "type": "object",
                    "properties": {
                        "suggestions": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "transaction_id": {"type": "integer"},
                                    "account_id": {"type": "integer"},
                                },
                                "required": ["transaction_id", "account_id"],
                                "additionalProperties": False,
                            },
                        }
                    },
                    "required": ["suggestions"],
                    "additionalProperties": False,
                },
            },
        },
        messages=[{"role": "user", "content": prompt}],
    )
    data = json.loads(text)
    return {s["transaction_id"]: s["account_id"] for s in data["suggestions"]}


def ask(question, context):
    """Answer a question using pre-computed report numbers (context = dict)."""
    if not available():
        return ("AI is not configured. Install `anthropic` and run `ant auth login` "
                "(or set ANTHROPIC_API_KEY) to enable questions.")
    return _create(
        max_tokens=16000,
        output_config={"effort": "low"},
        system=(
            "You are a friendly bookkeeping assistant for a small business owner. "
            "Answer ONLY from the JSON data provided; all amounts are in cents, so "
            "divide by 100 and show dollars. If the data can't answer the question, "
            "say so. Use short Markdown with headings or bullets when helpful. "
            "You are not a tax advisor - suggest an accountant for tax decisions."
        ),
        messages=[{
            "role": "user",
            "content": f"<books>\n{json.dumps(context)}\n</books>\n\nQuestion: {question}",
        }],
    )
