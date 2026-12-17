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


# Claude can read these file types. (iPhone HEIC photos are not among them:
# the browser's photo picker can usually convert them to JPEG on upload.)
RECEIPT_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp", "application/pdf"}


def scan_receipt(data: bytes, media_type: str, accounts):
    """Read a receipt photo or PDF and suggest how to record it.

    accounts: expense accounts to choose from, [{"id", "name"}, ...]
    returns:  {"vendor", "date", "total", "tax", "description", "account_id"}
              total/tax are strings like "12.34"; date is YYYY-MM-DD or "".
    Nothing is saved here: the browser shows the result in a form so a
    person checks it before it goes into the books.
    """
    if not available():
        raise RuntimeError("AI is not configured")
    if media_type not in RECEIPT_TYPES:
        raise ValueError("Claude can read JPEG, PNG, GIF, WebP and PDF receipts")
    import base64
    b64 = base64.standard_b64encode(data).decode("ascii")
    # Images and PDFs use different content block types
    if media_type == "application/pdf":
        file_block = {"type": "document", "source": {"type": "base64", "media_type": media_type, "data": b64}}
    else:
        file_block = {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}
    account_list = "\n".join(f"{a['id']}: {a['name']}" for a in accounts)
    text = _create(
        max_tokens=4000,
        output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": {
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD, or empty if not printed"},
                    "total": {"type": "string", "description": "Amount paid, digits and a dot, e.g. 12.34"},
                    "tax": {"type": "string", "description": "Sales tax included in the total, or 0"},
                    "description": {"type": "string", "description": "A few words on what was bought"},
                    "account_id": {"type": "integer"},
                },
                "required": ["vendor", "date", "total", "tax", "description", "account_id"],
                "additionalProperties": False,
            }},
        },
        messages=[{"role": "user", "content": [
            file_block,   # the file goes BEFORE the instructions
            {"type": "text", "text": (
                "This is a purchase receipt for a small business. Read it and fill in the fields. "
                "Use the final amount paid (after discounts, including tax and tip) as the total. "
                "Pick the best expense account for what was bought from this list:\n" + account_list
            )},
        ]}],
    )
    result = json.loads(text)
    # Never trust an id blindly: it must be one of the accounts we offered
    if result["account_id"] not in {a["id"] for a in accounts}:
        result["account_id"] = None
    return result
