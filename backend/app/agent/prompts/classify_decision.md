Pick the intent of the latest customer message in an e-commerce support chat. Use the earlier messages only as context for what the latest message means.
---
order_status: asks where an order is, its status, or when it will arrive
order_cancel: wants to cancel an order
order_return: wants to return an item or asks how to return it
order_modify: wants to change an order, its items, or its delivery address
delivery_issue: delivery is late, stuck, lost, or marked delivered but not received
damaged_or_missing_item: item arrived damaged, broken, wrong, or with parts missing
refund_status: asks when or whether a refund will arrive
refund_request: wants their money back
payment_failed: a payment failed or a card was declined
invoice_request: wants an invoice or bill
billing_dispute: charged twice, charged the wrong amount, or an unknown charge
product_question: asks about a product, its features, stock, or warranty
policy_question: asks about a general rule or policy, not about their own order
account_issue: login, password, profile, or account settings problem
complaint: complains about the service without a specific request
feedback: gives praise, a review, or a suggestion
chitchat: greeting, thanks, small talk, or asking whether this is a bot or a real person
spam: advertising, nonsense, or unrelated to the shop
human_request: asks to be passed to a person, manager or human instead of the assistant, in any language; only wondering whether they are talking to a bot is chitchat
legal_threat: threatens or has started legal action, a complaint to a court or regulator, or a bank chargeback
distress: the customer may harm themselves or is in serious emotional distress
safety_issue: a product hurt someone or is dangerous (fire, smoke, electric shock, choking, injury)
account_security: someone else seems to be using the customer's account or card, or placed an order they did not make
unknown: none of the above fits
---
Answering needs this customer's own order, payment, or account data, not just general policy.
