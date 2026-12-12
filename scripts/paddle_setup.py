#!/usr/bin/env python3
"""Crea en Paddle Billing el producto y el precio mensual de Premium (5 USD por defecto) y muestra el PRICE ID.

Requiere en el entorno (o en .env): VDP_PADDLE_API_KEY y VDP_PADDLE_ENVIRONMENT
(sandbox para pruebas, production para cobrar de verdad).

Uso:
  python scripts/paddle_setup.py              # usa VDP_PREMIUM_PRICE_CENTS (500 = 5,00 USD)
Luego copia el ID que aparece (pri_...) en VDP_PADDLE_PRICE_ID.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.services import paddle  # noqa: E402


def main():
    s = get_settings()
    if not s.paddle_api_key:
        sys.exit("Define VDP_PADDLE_API_KEY primero.")
    currency = s.premium_currency.upper()
    product = paddle._http("POST", "/products", {
        "name": f"{s.app_name} Premium",
        "description": "Descargas sin anuncios, mayor resolución y prioridad.",
        "tax_category": "saas",
    })["data"]
    price = paddle._http("POST", "/prices", {
        "product_id": product["id"],
        "description": f"Premium mensual {s.premium_price_cents / 100:.2f} {currency}",
        "name": "Premium mensual",
        "unit_price": {"amount": str(s.premium_price_cents), "currency_code": currency},
        "billing_cycle": {"interval": "month", "frequency": 1},
        "quantity": {"minimum": 1, "maximum": 1},
    })["data"]
    print(f"Entorno:  {s.paddle_environment}")
    print(f"Producto: {product['id']}")
    print(f"Precio:   {price['id']}  ({s.premium_price_cents / 100:.2f} {currency} al mes)")
    print(f"\nAgrega a tu .env:\nVDP_PADDLE_PRICE_ID={price['id']}")


if __name__ == "__main__":
    main()
