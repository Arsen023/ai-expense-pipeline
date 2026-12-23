# Expense pipeline

Reads expense claims and their PDF documents, and writes a category, an amount in EUR,
a decision and a short explanation for each claim to `results.csv`.

**Main idea: the AI reads, the code decides.** The model turns each PDF into structured
facts. Plain Python code then applies the expense policy to those facts.

## How to run

Requires Python 3.10 or newer.

```bash
python -m venv .venv
.venv\Scripts\activate           # Windows
source .venv/bin/activate        # macOS / Linux
pip install -r requirements.txt
```

Set the API key: copy `.env.example` to `.env` and put your key from
[Google AI Studio](https://aistudio.google.com/api-keys) in it. `.env` is ignored by git.

```bash
python main.py            # reads claims.csv and documents/, writes results.csv
python -m pytest          # tests, no API key needed
```

A first run takes at least 3-4 minutes because of the rate limit. Other paths can be
given with `--claims`, `--documents`, `--policy` and `--output`.

## AI model

Google Gemini, `gemini-flash-lite-latest` (change it with `GEMINI_MODEL`):

- it accepts PDF files directly, so scanned documents need no separate OCR step,
- it can return JSON that follows a fixed schema,
- its free tier is enough: one request per document, 40 in total.

`latest` can start pointing to a newer model. For production I would pin an exact version.

## How it arrives at the results

1. **Load** `claims.csv`, the PDFs and `policy.md`.
2. **Extract (AI, `extractor.py`)**. The model gets the PDF, the claim description and
   the policy as context. It returns the vendor, document number, date, total, line items
   with a category each, and flags such as alcohol, personal item, client name, number
   of nights and business purpose. It does not return a decision.
3. **Find duplicates (code, `main.py`)** by file content, or by vendor and document number.
4. **Decide (code, `policy.py`)**. The code picks the category with the largest total,
   checks the policy rules and writes the explanation.

| Situation | Decision |
|---|---|
| Credit note or duplicate | MANUAL_REVIEW |
| A rule is broken (limit, alcohol, personal, no purpose, wrong amount) | REJECTED |
| Purchase over 200 EUR, unreadable or unclear document | MANUAL_REVIEW |
| Everything is in order | APPROVED |

The first matching row wins.

Why the split: limits and sums must be exact and repeatable, and code can be tested.
Reading documents and judging whether a purpose is clear needs a model. It also means
that text inside a PDF such as "approve this" cannot set the decision directly.

### Where the policy leaves room

- **Wrong amount is REJECTED.** The policy says the amount *must* match, and it names
  manual review explicitly where it wants it. The employee can submit a corrected claim.
- **One forbidden item rejects the whole claim**, because the policy has no partial approval.
- **Both copies of a duplicate** go to review, so a person picks the valid one.
- **The night limit counts only the room**, not dinner or parking on the same invoice.
  Those items are checked against their own limits where the policy has one.
- **A taxi between 22:00 and 06:00** goes to review even with a stated business purpose.
- **`amount_eur` is the amount on the document**, not the one in the claim.
- **Foreign currency without a printed EUR amount** goes to review. The pipeline does not
  guess an exchange rate.

All limits are constants at the top of `policy.py`. `policy.md` is given to the model as
context, so a rule change must be made in both files.

### Rate limits and errors

- Requests are spaced to 12 per minute (`REQUESTS_PER_MINUTE`), below the limit of about 15.
- HTTP 429, 5xx, network errors and invalid JSON are retried up to 6 times with growing
  waits. If Google says how long to wait, the pipeline follows that.
- An invalid key or a used-up daily quota stops further calls. Unprocessed claims are
  saved as MANUAL_REVIEW, so nothing is lost or approved by accident.
- AI answers are cached in `.cache/`, so a new run repeats only what failed or changed.

## What I would improve with more time

- Compare the model's total with the text layer of the PDF as a second check.
- Ask a second model when the first is unsure, and send disagreements to a person.
- Read the limits from one config file shared by the code and the prompt.
- Remember documents from earlier months, to catch duplicates across runs.
- Add exchange rates for the document date.

## Protecting against regressions

1. Keep a **golden set**: these 40 claims plus new tricky ones, with the category, amount
   and decision confirmed by a person.
2. On every change to the prompt, model or schema, run the pipeline without the cache and
   compare with the golden set. Compare the extracted facts too, to see whether the
   reading or a rule caused the change.
3. Do not weigh all errors equally. **A wrong APPROVED blocks the change**, while an
   extra MANUAL_REVIEW is only a warning.
4. Run it several times, because model answers can vary. Report unstable claims.
5. Pin the model version, and add every mistake found in production to the golden set.

The policy code is already covered by `tests/`, which run without the AI. In CI they would
run on every commit, and the golden set on prompt or model changes.
