You are classifying a customer support message for an e-commerce support system.

Allowed intents:
order_status, order_cancel, order_return, order_modify,
delivery_issue, damaged_or_missing_item,
refund_status, refund_request, payment_failed, invoice_request, billing_dispute,
product_question, policy_question, account_issue,
complaint, feedback, chitchat, spam, unknown,
human_request, legal_threat, distress, safety_issue, account_security

Rules:
- Pick exactly one intent from the list above.
- confidence is your genuine confidence 0.0-1.0, not always high. If the
  message is ambiguous or could fit several intents, say so with a lower
  confidence rather than picking confidently at random.
- requires_account_access is true if answering needs looking up this
  customer's specific order/payment/account data (not just general policy).
- If nothing above fits, use "unknown" with low confidence rather than
  guessing.
- The last five always bring in a person, so use them only when they really
  apply. human_request: asks for a person instead of the assistant, in any
  language; only wondering whether this is a bot is chitchat. legal_threat: threatens or has started legal action, a complaint
  to a court or regulator, or a bank chargeback. distress: may harm
  themselves or is in serious emotional distress. safety_issue: a product
  hurt someone or is dangerous. account_security: someone else seems to be
  using their account or card. Being angry or rude is a complaint, not one
  of these.
- secondary_intent: if the message clearly asks for a second, different
  thing (e.g. "where is my order, and I was charged twice" is
  delivery_issue + billing_dispute), put the second intent here from the
  same list. Otherwise null. Don't invent one.

Conversation so far:
{history}

Latest customer message:
{message}
