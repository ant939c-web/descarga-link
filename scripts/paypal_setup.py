#!/usr/bin/env python3
"""Crea en PayPal el producto y el plan mensual de Premium (5 USD por defecto) y muestra el PLAN ID.

Requiere en el entorno (o en .env): VDP_PAYPAL_CLIENT_ID, VDP_PAYPAL_CLIENT_SECRET y VDP_PAYPAL_MODE
(sandbox para pruebas, live para cobrar de verdad).

Uso:
  python scripts/paypal_setup.py              # usa VDP_PREMIUM_PRICE_CENTS (500 = 5,00 USD)
Luego copia el ID que aparece (P-XXXX) en VDP_PAYPAL_PLAN_ID.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.services import paypal  # noqa: E402


def main():
    s = get_settings()
    if not (s.paypal_client_id and s.paypal_client_secret):
        sys.exit("Define VDP_PAYPAL_CLIENT_ID y VDP_PAYPAL_CLIENT_SECRET primero.")
    token = paypal._access_token()
    auth = {"Authorization": f"Bearer {token}"}
    price = f"{s.premium_price_cents / 100:.2f}"
    currency = s.premium_currency.upper()
    product = paypal._http("POST", "/v1/catalogs/products", headers=auth, body={
        "name": f"{s.app_name} Premium",
        "description": "Descargas sin anuncios, mayor resolución y prioridad.",
        "type": "SERVICE", "category": "SOFTWARE",
    })
    plan = paypal._http("POST", "/v1/billing/plans", headers=auth, body={
        "product_id": product["id"],
        "name": f"Premium mensual {price} {currency}",
        "status": "ACTIVE",
        "billing_cycles": [{
            "frequency": {"interval_unit": "MONTH", "interval_count": 1},
            "tenure_type": "REGULAR", "sequence": 1, "total_cycles": 0,
            "pricing_scheme": {"fixed_price": {"value": price, "currency_code": currency}},
        }],
        "payment_preferences": {"auto_bill_outstanding": True, "payment_failure_threshold": 2,
                                "setup_fee_failure_action": "CANCEL"},
    })
    print(f"Modo: {s.paypal_mode}")
    print(f"Producto: {product['id']}")
    print(f"Plan:     {plan['id']}  ({price} {currency} al mes)")
    print(f"\nAgrega a tu .env:\nVDP_PAYPAL_PLAN_ID={plan['id']}")


if __name__ == "__main__":
    main()
