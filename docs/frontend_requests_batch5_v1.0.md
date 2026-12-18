# Frontend notes — batch 5: approvals, approval rules, sending purchase orders (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs. Money is in naira (NGN).

**What changes for the Approvals screen:** stop showing unfulfilled sales and draft purchase orders there. Show `GET approvals/` instead: real requests, each with who asked, who decided, when and why.

## 1. Approval rules (Settings)

There is one configurable rule today: purchase orders at or above an amount need approval.

`GET approval-rules/` (permission: `VIEW_SETTINGS`)

```json
[{"action": "purchase_order", "action_label": "Purchase order", "is_active": false,
  "threshold": "0.00", "approver_roles": [], "updated_at": null}]
```

`PUT approval-rules/purchase_order/` (permission: `EDIT_SETTINGS`)

```json
{"is_active": true, "threshold": "100000.00", "approver_role_ids": ["<administrator-role-id>"]}
```

- **`threshold`:** a PO whose total is **at or above** this needs approval. Set it to `0` for every PO.
- **`approver_role_ids`:** the roles that may decide. If empty, anyone holding `APPROVE_REQUESTS` may. **The Owner always may.**
- **`is_active: false`** switches the rule off.
- Saving a rule is audited.

Sales discounts and credit limits stay as they are: there's no configurable rule for them. See section 4 for how a cashier asks.

## 2. The approvals list and decisions

`GET approvals/`

Filters:

- `?status=pending` (comma-separated: `pending`, `approved`, `rejected`, `cancelled`, `used`)
- `?action=purchase_order`
- `?mine=true`
- `?purchase=<po-id>`
- `?location=<branch-id>`

Who sees what:

- Deciders, and members with `VIEW_APPROVALS`, see every request in their branches.
- Everyone else sees only their own.

```json
{
  "id": "…", "action": "purchase_order", "action_label": "Purchase order",
  "status": "pending", "status_label": "Pending", "amount": "200000.00",
  "branch": {"id": "…", "name": "Lekki"},
  "customer": null,
  "purchase": {"id": "…", "purchase_number": "PO-2026-0012", "supplier": "Dangote Cement Depot", "status": "draft"},
  "note": "Site at Lekki needs cement",
  "details": {"purchase_number": "PO-2026-0012", "supplier": "Dangote Cement Depot", "lines": 1, "threshold": "100000.00"},
  "requested_by": {"id": "…", "name": "Tunde Bakare"}, "requested_at": "2026-12-18T09:12:00Z",
  "reviewer": null, "decided_at": null, "decision_note": "", "rejection_reason": "",
  "expires_at": null, "is_expired": false, "used_at": null,
  "allowed_actions": ["approve", "reject"]
}
```

**Use `allowed_actions` to decide which buttons to show.** It already applies all the rules below.

| Action | Route | Body |
|---|---|---|
| Approve | `POST approvals/{id}/approve/` | `{"note": "Go ahead"}` (optional) |
| Reject | `POST approvals/{id}/reject/` | `{"reason": "Order 60 bags, not 100"}` (**required**, shown to the requester) |
| Withdraw | `POST approvals/{id}/cancel/` | `{"reason": "…"}` (optional). Only the requester, only while pending. |

**Who decides:**

- **The Owner** always may.
- **Purchase orders:** the rule's roles, or anyone holding `APPROVE_REQUESTS` if the rule names none.
- **Till requests:** anyone holding `APPROVE_REQUESTS`.
- **Branch:** the decider must work at the request's branch.
- **Own requests:** nobody decides their own, except the Owner.

**Errors:**

- `403 CANNOT_DECIDE_OWN_REQUEST`
- `403 NOT_AN_APPROVER`
- `409 APPROVAL_NOT_PENDING` (already decided or withdrawn)
- `404` (not in the user's branches)

Every request, decision and withdrawal is audited under the new "Approvals" module.

## 3. Purchase orders: approve, then send

Approval and sending are **separate steps**, so "Accept & Send Order" is two calls:

1. `POST approvals/{id}/approve/`
2. `POST purchases/{id}/send/`

If step 2 fails, the PO stays approved and unsent. Show "Approved, but not sent" and offer to retry.

### New fields on every PO response

| Field | Meaning |
|---|---|
| `approval_required` | The rule applies at the current total. |
| `approval_status` | `none`, `pending`, `approved` or `rejected`. |
| `approved_amount` | The total the approval covers. |
| `approval_request` | The latest request: `id`, `status`, `amount`, `requested_by`, `requested_at`, `reviewer`, `decided_at`, `rejection_reason`. |
| `sent_at`, `sent_via`, `sent_to`, `sent_by_name` | When, how and by whom it went to the supplier. |
| `supplier_response`, `supplier_responded_at`, `supplier_response_note` | The supplier's answer, as recorded by staff. |

`available_actions` can now include `submit_for_approval`, `send_to_supplier` and `record_supplier_response`. `receive_goods` is left out while an unapproved draft needs approval.

### Send for approval

`POST purchases/{id}/submit-for-approval/` with `{"note": "Site at Lekki needs cement"}`. Permission: `CREATE_PURCHASE`.

- **Only for drafts at or above the threshold.** Otherwise you get `400 APPROVAL_NOT_REQUIRED`: under the threshold, already approved, or not a draft.
- **One request at a time:** `409 APPROVAL_ALREADY_PENDING` if one is already waiting.
- **Returns the PO.** `approval_status` is now `pending`.

### Until it's approved

These all give `409 PURCHASE_APPROVAL_REQUIRED`:

- sending the PO;
- setting `status: "ordered"` by editing it;
- receiving goods against the draft.

### Editing a PO after sending it for approval

- **While pending:** changing the total withdraws the request. Submit again.
- **After approval:** raising the total above `approved_amount` needs a new approval. Lowering it doesn't.

### Send to the supplier

`POST purchases/{id}/send/`. Permission: `CREATE_PURCHASE`.

```json
{"via": "email", "to": "orders@supplier.example", "message": "Please deliver before Friday."}
```

- **`via: email`** emails the PO as a PDF.
  - `to` defaults to the supplier's email.
  - Replies go to the business.
  - Errors: `400 NO_RECIPIENT_EMAIL` (no address), `502 EMAIL_NOT_SENT` (it didn't go), `429` (more than 10 sends of one PO in a day).
- **`via: whatsapp | phone | in_person | other`:** staff sent it themselves; this records when and how.
- **A draft becomes `ordered`.** The order date is set to today if empty.
- **An ordered PO can be sent again**, e.g. a corrected copy. This clears the previous supplier answer.
- **Returns the PO.**

### Supplier's answer

`POST purchases/{id}/supplier-response/` with `{"response": "accepted" | "declined" | "changes_requested", "note": "…"}`.

- **Only after the PO was sent.**
- **`note` is required** for `changes_requested`.
- **A declined order isn't cancelled automatically.**
- Permission: `CREATE_PURCHASE`.

### PO PDF

`GET purchases/{id}/pdf/` (`?download=1` to download). Permission: `VIEW_PURCHASES`.

It's the same document the supplier gets. Internal notes are never printed.

## 4. Sales: ask, then complete

When a cashier can't do something alone, they ask a manager first, then complete the sale with the approval.

1. **The sale is refused.** A sale on credit beyond the customer's limit, by someone without `APPROVE_REQUESTS`, gets `409 CREDIT_LIMIT_EXCEEDED`.
2. **The cashier asks:** `POST approvals/`

   ```json
   {"action": "invoice.credit_override", "amount": "30000.00", "warehouse_id": "<branch-id>",
    "customer_id": "<customer-id>", "note": "Regular customer, pays monthly"}
   ```

   - `amount` is the sale total.
   - `customer_id` is required. Walk-in customers can't buy on credit.
3. **A manager approves it** on the approvals list.
4. **The cashier completes the sale** with `"credit_approval_id": "<request-id>"` on `POST sales/`, `POST carts/{id}/checkout/` or `POST invoices/{id}/confirm/`.

The approval:

- works only for the person who asked;
- covers that customer, up to `amount`;
- can be used once;
- lasts 24 hours (`expires_at`).

If it can't be used, the `409 CREDIT_LIMIT_EXCEEDED` response says why in `context.approval_error`, e.g. "This approval is used, so it can't be used." or "The approval covers up to 20000.00; this is 30000.00."

**Invoice discounts** work the same way:

- `action: "invoice.discount"`, with `amount` = the discount.
- Use `discount_approval_id` on the invoice. It's for people without `APPLY_DISCOUNT`.

Polling `GET approvals/{id}/` (or `?mine=true&status=pending`) shows when the manager has decided.

## Not in this batch

- **Push or in-app notifications** for new requests and decisions are wired in batch 7 (the `pending_approval` notification type already exists).
- **Stock adjustments and sale returns** keep their own approval screens and endpoints. They're not in `GET approvals/` yet.
- **The dashboard's "Pending approvals" card** still counts stock adjustments only.
