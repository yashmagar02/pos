from app.tenant_currency import (
    apply_tenant_currency_api_dict,
    effective_tenant_currency_code,
    new_tenant_currency_fields,
    normalize_tenant_currency_fields,
    sync_tenant_currency_symbol_from_code,
    validate_tenant_currency_code,
)


def test_normalize_defaults_to_eur():
    assert normalize_tenant_currency_fields(None, None) == ("EUR", "€")
    assert normalize_tenant_currency_fields("", "$") == ("EUR", "€")


def test_normalize_usd():
    assert normalize_tenant_currency_fields("usd", None) == ("USD", "$")


def test_apply_dict_mutates():
    d = {"currency_code": None, "currency": "$"}
    apply_tenant_currency_api_dict(d)
    assert d["currency_code"] == "EUR"
    assert d["currency"] == "€"


def test_apply_dict_keeps_usd():
    d = {"currency_code": "USD", "currency": "€"}
    apply_tenant_currency_api_dict(d)
    assert d["currency_code"] == "USD"
    assert d["currency"] == "$"


def test_sync_symbol():
    assert sync_tenant_currency_symbol_from_code("EUR") == "€"
    assert sync_tenant_currency_symbol_from_code(None) is None


def test_india_currency_defaults_and_validation():
    assert new_tenant_currency_fields("india") == {"currency_code": "INR", "currency": "₹"}
    assert new_tenant_currency_fields("satisfecho") == {}
    assert effective_tenant_currency_code(None, "india") == "INR"
    assert validate_tenant_currency_code(" inr ", "india") == "INR"


def test_india_currency_rejects_non_inr_and_clearing():
    import pytest

    with pytest.raises(ValueError, match="fixed to INR"):
        validate_tenant_currency_code("EUR", "india")
    with pytest.raises(ValueError, match="required"):
        validate_tenant_currency_code("", "india")
    assert effective_tenant_currency_code("EUR", "india") == "INR"


def test_non_india_currency_behavior_is_preserved():
    assert new_tenant_currency_fields("satisfecho") == {}
    assert validate_tenant_currency_code(" usd ", "satisfecho") == "USD"
    assert validate_tenant_currency_code("", "satisfecho") is None
    assert effective_tenant_currency_code(None, "satisfecho") == "EUR"


def test_api_default_can_be_inr_without_changing_eur_default():
    d = {"currency_code": None, "currency": None}
    apply_tenant_currency_api_dict(d, default_currency_code="INR")
    assert d == {"currency_code": "INR", "currency": "₹"}
    assert normalize_tenant_currency_fields(None, None) == ("EUR", "€")
