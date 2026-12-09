# Document Automation Agent (DocFlow)

Turns **invoices and receipts** (digital PDFs, scans, phone photos) into **validated, structured data**. Documents that pass every check flow straight into your systems (CSV, Google Sheets, or any webhook such as n8n, Make, Zapier or an ERP). Anything doubtful goes to a **human review screen** together with the exact reason it was held.

Built around one idea: **an extraction is only as useful as your ability to know when it's wrong.** The project includes an **eval harness** that measures that directly, and CI fails if a wrong document would ever be auto-approved.

![CI](https://github.com/hamzaN1/document-automation-agent/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

<p align="center">
  <img src="docs/review-wrong-total.png" width="860" alt="Review screen: the receipt next to every check, with the failed total highlighted">
  <br><sub>A receipt printed with the wrong total. Every check is listed with its arithmetic, so the reviewer can see what passed as well as what failed.</sub>
</p>

| Invoice queue | Auto-approved receipt |
|---|---|
| <img src="docs/queue.png" alt="Queue with status bar, filters and reasons each document was held"> | <img src="docs/auto-approved.png" alt="A receipt that passed all checks"> |

<sub>Screenshots show real output from the rule-based baseline extractor on the synthetic dataset.</sub>

## How it works

```mermaid
flowchart LR
    U[Upload<br/>API / UI / CLI] --> I[Ingest]
    I -->|digital PDF| T[Text layer]
    I -->|scan / photo| O[Page images<br/>+ Tesseract OCR]
    T --> X[LLM extraction<br/>structured outputs]
    O --> X
    X --> V{Validation}
    V -->|fixable check failed| R[Self-correction:<br/>re-read with the failed checks]
    R --> V
    V -->|all checks pass| A[Auto-approve] --> E[Export<br/>CSV · Sheets · webhook]
    V -->|any issue| H[Human review] -->|approve / correct| E
    H -->|corrections logged| L[(Audit trail)]
```

1. **Ingest.** Digital PDFs use their text layer (exact and free). Scans and photos are rendered to images; in `auto` mode the LLM reads the image directly (vision), with Tesseract OCR text as a hint.
2. **Extract.** OpenAI **structured outputs** parse the response straight into a Pydantic schema, so the JSON is always valid and fields can't be invented. The prompt tells the model to copy printed values, never to "fix" them.
3. **Validate.** Independent checks that don't trust the model:
   - **Arithmetic**: qty × unit price = line amount, sum of lines = subtotal, subtotal + VAT = total, VAT = rate × subtotal.
   - **Vendor master**: the supplier's TRN must exist and its registered name must match the name on the document.
   - **Bill-to**: the invoice must be addressed to one of *our* entities.
   - **Format and sanity**: 15-digit UAE TRN, ISO dates, nothing dated in the future, due date after issue date, ISO currency, standard UAE VAT rates.
   - **Duplicates**: same supplier and invoice number already processed, or the same file uploaded twice (hash).
4. **Self-correct.** If a *fixable* check fails, the model gets one more look at the document, told exactly which checks failed. The retry is kept only if it has no more errors than the first attempt, so it can never make things worse. Supplier-side errors (a wrongly printed total) survive the retry and go to review, as they should.
5. **Route.** Auto-approve only when **every** check passes. Everything else goes to review with reasons, highlighted fields and an editable form. Reviewer corrections are stored as a field-level diff next to the original machine output.
6. **Export.** Approved data goes to CSV, Google Sheets and/or a **signed webhook** (`X-DocFlow-Signature: sha256=…`, same scheme as Stripe/GitHub). Export failures are recorded and retryable; they never undo an approval.

## Evaluation

There's no public dataset of real invoices, so `evals/synth.py` generates a **labelled synthetic dataset**:
- 3 layouts: a classic tax invoice, a modern two-column invoice and a narrow till receipt
- ~35% degraded "scans" (rotated, blurred, noisy JPEG)
- ~10–15% containing **deliberate supplier errors** (wrong total, wrong VAT)
- a vendor master with one vendor deliberately missing

`evals/run_eval.py` runs the *full* routing logic on it and reports:

| Metric | Why it matters |
|---|---|
| **Wrong but auto-approved** | Bad data that reached accounting without a human. **Must be 0.** |
| **Supplier errors caught** | Share of invoices with a wrong total or VAT that were routed to review |
| **STP rate** (straight-through processing) | Share of documents needing no human at all. This is the ROI number. |
| **Posting accuracy** | All fields that get posted or paid are right (supplier, TRN, number, dates, amounts, lines) |
| Field accuracy, by layout, by scan vs digital | Where to improve next |
| Tokens, latency, **cost per 1,000 docs** | What it costs to run |

### Results

**Rule-based baseline** (regexes, no AI; [full report](evals/results/baseline-regex.md)) on 60 documents:

| | Baseline (regex) |
|---|---|
| Wrong but auto-approved | **0** |
| Supplier errors caught | **100%** |
| STP rate | 25% |
| Posting accuracy | 50% |

The baseline shows why validation matters. Hand-written rules break on two-column layouts and OCR noise and get half the documents wrong, **yet nothing wrong is auto-approved**, because every error trips a check and lands in review. The validation layer makes the system *safe*; a better extractor makes it *useful* by raising the STP rate.

**LLM extraction**: run `make eval-llm` with your key to fill this in:

| | Baseline (regex) | `gpt-4.1-mini` |
|---|---|---|
| Wrong but auto-approved | 0 | _run the eval_ |
| Supplier errors caught | 100% | _run the eval_ |
| STP rate | 25% | _run the eval_ |
| Cost per 1,000 docs | $0 | _run the eval_ |

The `baseline-eval` CI job regenerates the dataset and fails the build if any wrong document would be auto-approved, so a code change can't silently break routing safety.

## Quickstart

```bash
git clone https://github.com/hamzaN1/document-automation-agent.git
cd document-automation-agent
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"            # needs `tesseract-ocr` installed for scans in text mode
cp .env.example .env               # add OPENAI_API_KEY (or set EXTRACTOR=baseline)
```

**Process files from the command line:**

```bash
docflow process samples/
docflow process samples/receipt-photo.jpg --json
```

**Run the API and review UI:**

```bash
docflow serve                      # http://localhost:8000/ui  (admin / change-me)
```

Upload the files in [`samples/`](samples) to see each path: a clean digital invoice, a scanned invoice, a phone-photo receipt, and a receipt whose total was printed wrong. Interactive API docs are at `/docs`.

**Docker:** `docker compose up --build`

**Run the evals:**

```bash
make eval-baseline                 # free, offline
make eval-llm                      # uses OPENAI_API_KEY
python -m evals.run_eval --extractor openai --model gpt-4.1 --input-mode vision
```

## API

| Method | Path | |
|---|---|---|
| `POST` | `/api/documents` | Upload one or more files (multipart). Returns `202` with ids; processing runs in the background. |
| `GET` | `/api/documents?status=needs_review` | List documents |
| `GET` | `/api/documents/{id}` | Data, issues, status, tokens, timings, corrections |
| `POST` | `/api/documents/{id}/approve` | Approve, optionally with corrected data in the body |
| `POST` | `/api/documents/{id}/reject` | `{"reason": "..."}` |
| `POST` | `/api/documents/{id}/reprocess` | Re-run extraction |
| `POST` | `/api/documents/{id}/export` | Retry a failed export |

Set `API_KEY` to require an `X-API-Key` header.

**n8n example:** a *Gmail Trigger* (attachments) node feeds an *HTTP Request* node that posts the file to `/api/documents`. DocFlow then calls your *Webhook* node with `invoice.approved` events, and you route them to Xero/QuickBooks/Sheets.

## Design decisions

- **Validation instead of LLM "confidence".** Self-reported confidence scores aren't calibrated. Invoices carry their own checksums (the arithmetic), and businesses have reference data (the vendor master). Both are independent of the model, so agreement between them means something.
- **The eval measures the business risk, not just accuracy.** 95% field accuracy is worthless if the 5% flows into the ledger unchecked. The headline metric is *wrong but auto-approved*, and CI enforces it.
- **The evals found a real gap.** The first eval run showed arithmetic can't catch a wrong *name*: 26 documents with a garbled supplier or customer name passed every math check and were auto-approved. That led to the vendor-master and bill-to checks, which brought the number to 0.
- **Copy, don't fix.** The prompt forbids correcting printed values. If the model "helpfully" fixed a wrong total, the supplier's error would be approved silently.
- **Bounded self-correction.** One retry, only for fixable checks (not duplicates or unknown vendors), and kept only if it isn't worse.
- **Text when possible, vision when needed.** Digital PDFs go as text (cheap, exact). Scans go as images, because vision models handle skew and noise better than OCR → text → LLM.
- **Human corrections are data.** The machine output is stored separately from the approved data, together with a field-level diff. That is the dataset for improving prompts or fine-tuning later.
- **Pluggable everything.** Extractors (LLM / regex), exporters and the reference data are interfaces; tests run fully offline with a scripted extractor.

## Project layout

```
docflow/
├── extract/       # OpenAI structured-output extractor, regex baseline, interface
├── web/           # FastAPI: JSON API + review UI (Jinja2)
├── ingest.py      # PDF text layer, page rendering, Tesseract OCR
├── schemas.py     # the one Pydantic schema used everywhere
├── validate.py    # arithmetic, format, vendor master, duplicates
├── reference.py   # vendor master + our entities, fuzzy name matching
├── pipeline.py    # extract → validate → self-correct → route → export
├── exporters.py   # CSV, signed webhook, Google Sheets
└── cli.py         # `docflow process` / `docflow serve`
evals/
├── synth.py       # labelled synthetic dataset generator
├── run_eval.py    # metrics + markdown report
└── results/       # committed reports
config/vendors.csv # demo vendor master
samples/           # documents to try
```

## Roadmap

- Email inbox ingestion (IMAP / Gmail API)
- Purchase-order matching (3-way match: PO ↔ invoice ↔ goods receipt)
- Per-field bounding boxes so the review screen highlights where a value came from
- Use reviewer corrections as few-shot examples per supplier
- Arabic and bilingual invoices in the synthetic dataset

## License

MIT. All companies, TRNs and documents in this repository are synthetic.
