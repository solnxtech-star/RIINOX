# Frontend notes — batch 7: notifications, expense editing, Manager categories (v1.0)

All routes are under `/api/organizations/{org_id}/`. Use dashed UUIDs. Money is in naira (NGN).

There are no new endpoints in this batch. Notifications arrive through the existing list and live push, with the same fields as before.

## 1. Approval alerts (purchase orders, credit, discounts)

Batch 5 approval requests now send notifications.

| When | Event | Who gets it |
|---|---|---|
| A PO is sent for approval, or a cashier asks for a credit or discount approval | `pending_approval` | The people who may approve that request and work at its branch. For POs, that's the roles named on the PO rule, or anyone holding `APPROVE_REQUESTS` if the rule names none. The Owner always gets it. The requester doesn't. |
| A pending request is withdrawn (by the requester, or because the PO total changed or the PO was cancelled) | `pending_approval`, title "Approval request withdrawn" | The same people. It says "No action needed". |
| A request is approved or rejected | `approval_decision` | The requester, plus the event's recipient roles. Rejections include the reason. Till approvals remind the cashier to use the approval within 24 hours. |

**How to show them**

- **Links:** each notification's `link` is `{"resource": "approvals", "query": {"id": "<approval-id>"}}`. Open the request on the Approvals screen.
- **Grouping:** several waiting requests group into one row, "N requests are waiting for your approval". The grouped link is now `{"resource": "approvals"}` for every request type. Before, it was `inventory/adjustments`. Stock adjustments and returns still link to their own screens individually.
- **Recipients setting:** for these three request types, the Recipients dropdown on Pending Approvals doesn't decide who is told; the approval rule does. The event's on/off and email switches, and each person's own mutes, still apply.
- **`data`:** `approval_id`, `action` (`purchase_order`, `invoice.credit_override` or `invoice.discount`) and `amount`. Decisions also include `decision`.

## 2. Failed Transaction now sends

Failed Transaction is sent when a recorded **customer payment is reversed**, for example a transfer that never landed or a POS payment that failed (`POST payments/{id}/reverse/`).

- **Who gets it:** Manager and Accountant by default, at the invoice's branch. The person who reversed it doesn't.
- **Message:** the amount, the method, the invoice number, the customer and the reason.
- **`link`:** `{"resource": "invoices", "query": {"id": "<invoice-id>"}}`.
- **`data`:** `invoice_id`, `receipt_number`, `amount`, `reason`.
- **Settings screen:** this event now returns `triggered: true`, so remove its "coming soon" hint.

**Incoming Sales Orders** still returns `triggered: false`, because RIINOX has no sales orders yet. Keep its "coming soon" hint.

## 3. Who can edit an expense

`PATCH expenses/{id}/` is now allowed only for:

- the person who recorded the expense, or
- members holding `VOID_EXPENSE` (Owner and Administrator by default).

Anyone else gets `403 EXPENSE_EDIT_NOT_ALLOWED`.

Each expense now has `can_edit` (true or false) for the signed-in member, in both the list and the detail. Show the edit button only when it's true. A voided expense always returns `can_edit: false`.

## 4. Manager can manage categories

The default **Manager** role now has `MANAGE_CATEGORIES`, so Managers can create and edit product categories. Existing businesses' Manager roles get it when this release deploys.
