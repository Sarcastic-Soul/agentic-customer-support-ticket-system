"""The "final database state" both tau2 scripts compare, as one plain-dict
view of a tau2 order. No tau2 or app imports, so prepare_tasks.py (tau2 venv)
and run_tau2.py (backend venv) share exactly the same definition.

A view is built from a tau2 order as JSON (db.json / Order.model_dump()):
  status          tau2 status ("pending", "pending (item modified)", ...)
  items           sorted item ids (a swap on a pending order changes them)
  address         the order's shipping address, tau2 field names
  modify_payments price-difference payments added by an item swap, as
                  [type, amount, payment_method_id]; only for swapped orders
  return_items    sorted item ids of a return
  exchange        {items, new_items, payment_method_id, price_difference}
                  for an exchange, else None
Cancel reasons and the refund method of a return are scored apart from this
(see run_tau2.py), so they are not part of the view.
"""

ADDRESS_KEYS = ("address1", "address2", "city", "state", "country", "zip")


def address_view(address: dict) -> dict:
    return {k: address.get(k, "") for k in ADDRESS_KEYS}


def tau_view(order: dict, initial_payment_count: int) -> dict:
    status = order["status"]
    modify_payments = []
    if status == "pending (item modified)":
        modify_payments = sorted(
            [p["transaction_type"], round(float(p["amount"]), 2), p["payment_method_id"]]
            for p in order["payment_history"][initial_payment_count:]
        )
    exchange = None
    if status == "exchange requested":
        exchange = {
            "items": sorted(order.get("exchange_items") or []),
            "new_items": sorted(order.get("exchange_new_items") or []),
            "payment_method_id": order.get("exchange_payment_method_id"),
            "price_difference": round(float(order.get("exchange_price_difference") or 0), 2),
        }
    return {
        "status": status,
        "items": sorted(i["item_id"] for i in order["items"]),
        "address": address_view(order["address"]),
        "modify_payments": modify_payments,
        "return_items": sorted(order.get("return_items") or []),
        "exchange": exchange,
    }
