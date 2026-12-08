# Eval: `baseline:regex`

60 synthetic documents.

| Metric | Value |
|---|---|
| documents | 60 |
| document_accuracy | 31.7% |
| posting accuracy (critical fields + lines) | 50.0% |
| line_item_accuracy | 90.0% |
| auto_approved (STP rate) | 25.0% |
| auto_approved on clean docs | 28.3% |
| WRONG but auto-approved | 0 docs |
| supplier errors caught | 100.0% |
| self-corrections kept | 0 docs |
| avg seconds / doc | 0.21 |
| tokens (in / out) | 0 / 0 |
| est. cost per 1,000 docs | n/a |

## Field accuracy

| Field | Accuracy |
|---|---|
| document_type | 100.0% |
| supplier_name | 61.7% |
| supplier_trn | 98.3% |
| invoice_number | 100.0% |
| invoice_date | 98.3% |
| due_date | 100.0% |
| customer_name | 76.7% |
| currency | 100.0% |
| subtotal | 95.0% |
| vat_rate | 100.0% |
| vat_amount | 98.3% |
| total | 100.0% |

## By variant

| variant | docs | doc accuracy | auto-approved | wrong & auto-approved |
|---|---|---|---|---|
| digital | 37 | 35.1% | 29.7% | 0 |
| scan | 23 | 26.1% | 17.4% | 0 |

## By template

| template | docs | doc accuracy | auto-approved | wrong & auto-approved |
|---|---|---|---|---|
| classic | 23 | 0.0% | 0.0% | 0 |
| modern | 14 | 0.0% | 0.0% | 0 |
| receipt | 23 | 82.6% | 65.2% | 0 |
