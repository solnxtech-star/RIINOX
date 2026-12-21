# Frontend notes — batch 3: split payment, invoice PDF and email, reminders (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs.

## 1. Split payment (several methods at once)

A customer can pay one sale or invoice partly by one method and partly by another, for example NGN 10,000 cash and NGN 20,000 transfer.

### At checkout

On `POST sales/` and `POST carts/{id}/checkout/`, send `payments` (a list) **instead of** `payment`:

```json
"payments": [
  {"method": "cash", "amount": "10000.00"},
  {"method": "bank_transfer", "amount": "20000.00", "reference": "TRF-881"}
]
```

### Paying an invoice later

On `POST payments/`, send `invoice_id` and `payments`. Leave out `method`, `amount` and `reference`; those go on each part.

### Rules (both places)

- **2 to 5 parts.** For one method, keep using `payment` / `method` as before.
- **Every part needs an amount above 0.** References are optional, but parts can't share one.
- **Only cash can go above what's owed.** The extra comes back as `change_due` and comes off the cash part.
  - Example: owed NGN 50,000; transfer NGN 30,000 + cash NGN 25,000 gives `change_due` 5,000, and cash is recorded as 20,000.
- **Non-cash parts over the balance:** `409 PAYMENT_EXCEEDS_BALANCE`.
- **Sending both `payment` and `payments`:** 400.
- **A walk-in sale** must still be paid in full in total.
- **Retries:** resending a split with the same references returns the first line with `replayed: true`. Nothing is recorded twice.

### What you get back

- **Each part is its own payment line** with its own receipt number and method, so reports by method stay correct.
- **Parts paid together share `tender_group`.**
- **`POST payments/` returns the first line.** Its `split_parts` lists every part (receipt number, method, amount, reference, `is_voided`); print those together on one receipt.
- **Sale responses now include `payments`:** every payment line on the sale's invoice, oldest first, with `tender_group`. A single-method sale has one line with `tender_group: null`.
- **Reversing one part** (e.g. a bounced transfer) is allowed. The other parts stay; the reversed part shows `is_voided: true` in `split_parts`.

## 2. Invoice PDF

`GET invoices/{id}/pdf/`

- Opens in the browser. Add `?download=1` to save it as a file.
- Needs `VIEW_INVOICES` and access to the invoice's location.

What's on it:
- the branch's logo, else the organisation's;
- the business's contact details;
- `header_text` and `footer_text`;
- the customer, the lines, the totals, what's been paid, credit notes and the balance due.

Drafts show **DRAFT** and voided invoices show **VOID**.

Amounts use the currency code ("NGN 45,000.00"): the PDF fonts have no ₦ sign.

The uploaded invoice templates (`invoice_template`) are **not** used. Every organisation gets this one layout.

## 3. Email the invoice

`POST invoices/{id}/email/`

Body (all optional):

```json
{"to": "procurement@example.ng", "message": "Thanks for your order."}
```

- **Recipient:** the customer's email on the invoice. `to` overrides it.
- **The PDF is attached.**
- **Sender:** the email shows the business's name, and replies go to the organisation's email.
- **Response:** the invoice detail, with `last_emailed_at` set.

**Errors:**

| Code | When |
|---|---|
| `409 INVOICE_NOT_SENDABLE` | A draft or voided invoice |
| `400 NO_RECIPIENT_EMAIL` | No email on the invoice and no `to`, or `to` is invalid |
| `429 TOO_MANY_EMAILS` | More than 10 emails for one invoice in a day (invoice and reminder emails count together) |
| `502 EMAIL_NOT_SENT` | The mail provider failed. Nothing is recorded; let the user try again |

## 4. Payment reminders

**Manual:** `POST invoices/{id}/remind/`, with the same body and errors as email.

- Only for confirmed, partially paid or overdue invoices with money still owed. Otherwise `409 INVOICE_NOT_SENDABLE`.
- Response: the invoice detail, with `reminder_count` and `last_reminded_at` updated.
- Show the button only when `balance_due > 0` and the status is confirmed, partially paid or overdue.

**Automatic:** an organisation setting, **off by default**. Read and update it on the organisation, next to the other business settings:

| Field | Default | Meaning |
|---|---|---|
| `invoice_reminders_enabled` | `false` | Switch automatic reminders on |
| `invoice_reminder_interval_days` | `7` (1–60) | First reminder this many days after the due date, then again every this many days while unpaid |

- **At most 3 automatic reminders per invoice.**
- **A manual reminder resets the clock:** no automatic one is sent within the interval after it.
- **Invoices whose customer has no email are skipped.**

Suggested settings copy: "Email customers automatically when an invoice is overdue."

## New fields

| Where | Field | Meaning |
|---|---|---|
| Invoice detail | `last_emailed_at` | When the invoice was last emailed |
| Invoice detail | `reminder_count` | Reminders sent so far (manual and automatic) |
| Invoice detail | `last_reminded_at` | When the last reminder was sent |
| Payment | `tender_group`, `split_parts` | Split payments, see above |
| Sale | `payments` | Payment lines on the sale's invoice |
| Organisation | `invoice_reminders_enabled`, `invoice_reminder_interval_days` | Automatic reminders |

The audit log gains "Invoice emailed" and "Invoice reminder sent".
