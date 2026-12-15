"""Normalize tenant currency fields for API responses (GitHub #41)."""

# Display symbols for common ISO 4217 codes (legacy `Tenant.currency` column + JSON fields).
_DISPLAY_SYMBOL_BY_ISO: dict[str, str] = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
    "JPY": "¥",
    "MXN": "$",
    "CHF": "CHF",
    "CAD": "C$",
    "AUD": "A$",
    "INR": "₹",
    "CNY": "¥",
    "TWD": "NT$",
    "BRL": "R$",
    "PLN": "zł",
    "SEK": "kr",
    "NOK": "kr",
    "DKK": "kr",
    "NZD": "NZ$",
    "KRW": "₩",
    "ILS": "₪",
    "ZAR": "R",
    "HKD": "HK$",
    "SGD": "S$",
    "THB": "฿",
    "MYR": "RM",
    "PHP": "₱",
    "CZK": "Kč",
    "HUF": "Ft",
}


def is_india_edition(product_edition: str | None) -> bool:
    return (product_edition or "").strip().lower() == "india"


def new_tenant_currency_fields(product_edition: str | None) -> dict[str, str]:
    """Currency metadata to initialize a tenant without changing other editions."""
    return {"currency_code": "INR", "currency": "₹"} if is_india_edition(product_edition) else {}


def effective_tenant_currency_code(
    currency_code: str | None,
    product_edition: str | None,
) -> str:
    """Return the configured code, with INR as the India-edition default."""
    if is_india_edition(product_edition):
        return "INR"
    return (currency_code or "").strip().upper() or "EUR"


def validate_tenant_currency_code(
    currency_code: str | None,
    product_edition: str | None,
) -> str | None:
    """Normalize a settings input and enforce the India-edition currency invariant."""
    code = (currency_code or "").strip().upper()
    if not code:
        if is_india_edition(product_edition):
            raise ValueError("currency_code is required and fixed to INR in India edition")
        return None
    if len(code) != 3 or not code.isalpha():
        raise ValueError("currency_code must be a 3-letter ISO code (e.g. EUR)")
    if is_india_edition(product_edition) and code != "INR":
        raise ValueError("currency_code is fixed to INR in India edition")
    return code


def normalize_tenant_currency_fields(
    currency_code: str | None,
    currency: str | None,
    *,
    default_currency_code: str = "EUR",
) -> tuple[str, str]:
    """Return (iso_code, display_symbol), using the requested edition default."""
    code = (currency_code or "").strip().upper()
    if not code:
        code = default_currency_code.strip().upper() or "EUR"
    sym = _DISPLAY_SYMBOL_BY_ISO.get(code)
    if sym is not None:
        return (code, sym)
    legacy = (currency or "").strip()
    return (code, legacy if legacy else code)


def apply_tenant_currency_api_dict(
    d: dict,
    *,
    default_currency_code: str = "EUR",
    force_currency_code: str | None = None,
) -> None:
    """Mutate tenant-like dict in place for consistent currency_code + currency."""
    if force_currency_code:
        d["currency_code"] = force_currency_code
    c, s = normalize_tenant_currency_fields(
        d.get("currency_code"),
        d.get("currency"),
        default_currency_code=default_currency_code,
    )
    d["currency_code"] = c
    d["currency"] = s


def sync_tenant_currency_symbol_from_code(currency_code: str | None) -> str | None:
    """Canonical display symbol to store on Tenant.currency when ISO code is set."""
    if not currency_code or not isinstance(currency_code, str):
        return None
    raw = currency_code.strip().upper()
    if len(raw) != 3 or not raw.isalpha():
        return None
    _, sym = normalize_tenant_currency_fields(raw, None)
    return sym
