# Frontend notes — batch 2: money corrections (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs.

## 1. Reverse a customer payment

`POST payments/{receipt_id}/reverse/`

Body: `{"reason": "Transfer bounced"}`. The reason is required; a blank one returns 400.

- **Who can do it:** the new `REVERSE_PAYMENT` permission. Owner and Administrator have it by default; everyone else gets 403. Hide the button when the user lacks it.
- **Response:** the payment, with `is_voided: true`, `voided_at`, `voided_by` and `void_reason`.
- **What changes:**
  - The amount goes back on the invoice: Paid becomes Partially paid, or Confirmed/Overdue if nothing is left paid.
  - The sale's payment status and the customer's balance update.
  - An archived invoice that is owed again comes back to the default list.
- **Calling it twice** returns the same payment unchanged, so retries are safe.
- **409 `PAYMENT_NOT_REVERSIBLE`:**
  - part of the payment was already refunded; or
  - the invoice is void.
- **404:** the payment is not in this organisation or the user's locations.

Show reversed payments struck through or labelled "Reversed", with the reason. They stay in the payments list.

## 2. Reverse a supplier payment

`POST purchases/{purchase_id}/payments/{payment_id}/reverse/`

Body: `{"reason": "..."}`. Same permission and rules as customer payments.

The purchase order's `amount_paid` and `payment_status` go back (Partially paid or Unpaid), and so does its supplier invoice.

Supplier payments now also return `voided_at`, `voided_by`, `voided_by_name` and `void_reason`.

## 3. Void a supplier invoice

`POST purchases/{purchase_id}/purchase-invoice/{invoice_id}/void/`

Body: `{"reason": "..."}`. Needs `CANCEL_INVOICE`.

- **Only when the purchase order has no live payments.** Otherwise you get 400 with `invoice: "This purchase order has payments. Reverse them first…"`. Reverse the payments first, then void.
- **Unchanged:** the purchase order, the received stock and the returns. A corrected supplier invoice can then be recorded.
- **Response:** the supplier invoice with `status: "cancelled"` and its void details.
- **Calling it twice** is safe.

## 4. Credit notes on returns

Every completed sale return now issues a numbered credit note (`CN-000001`) against the sale's invoice.

1. **It reduces what the customer owes first.** For example, a NGN 30,000 credit sale with a NGN 15,000 return now owes NGN 15,000.
2. **Anything left over is refunded,** as before (the customer had already paid for those goods).

Example: invoice of NGN 30,000, NGN 20,000 paid, a return worth NGN 30,000:
- NGN 10,000 comes off the balance, so the invoice becomes Paid;
- NGN 20,000 is refunded.

**New fields:**

| Where | Field | Meaning |
|---|---|---|
| Invoice list and detail | `credited_amount` | Total taken off by credit notes. `balance_due = total − amount_paid − credited_amount`. |
| Invoice detail | `credit_notes[]` | `id`, `credit_note_number`, `issue_date`, `amount`, `applied_amount` (off the balance), `refunded_amount` (paid back), `reason` |
| Sale return | `credit_note` | The same object, or `null` while pending, rejected or cancelled, and on returns completed before this release |
| Payment → `invoice` | `credited_amount` | Shown next to `balance_due` |

**Show on the invoice:** a "Credit notes" section listing each credit note.

**Use `balance_due` from the API.** Don't compute `total − amount_paid` yourself; that would now be wrong whenever credits exist.

**An invoice with a credit note counts as having activity**, the same as one with payments. Void-and-correct is refused for it.

## Not in this batch

- A standalone credit notes list page.
- Credit note PDF or email.
