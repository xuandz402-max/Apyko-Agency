"""Ô nhập tiền VNĐ: dấu chấm ngăn cách nghìn (8.513.000) toàn app.

- Giao diện: binder dùng chung ở base.html gắn mọi input.money; ô tiền ở
  GMV / sản phẩm / affiliate có class money + type text.
- Máy chủ: parse đúng chuỗi tiền có dấu chấm/phẩy ngăn cách nghìn ở các
  đường chính; % thập phân ("1.5") không bị đổi ý nghĩa.
"""

from pathlib import Path

from app.affiliate import validate_affiliate_payload
from app.daily import validate_daily_report
from app.gmv import validate_gmv_entry
from app.pricing import validate_pricing_payload, validate_settings_payload
from app.validation import payload_from_input, validate_product

TEMPLATES = Path("templates")


def _read(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


# ------------------------------ máy chủ ------------------------------


def test_gmv_entry_parses_dotted_money():
    clean, errors = validate_gmv_entry(
        {
            "date": "2026-12-05",
            "views": 91600,
            "clicks": 2900,
            "conversions": 48,
            "revenue_vnd": "8.513.000",
            "ad_cost": "977.000",
        }
    )
    assert errors == {}
    assert clean["revenue_vnd"] == 8513000
    assert clean["ad_cost"] == 977000


def test_daily_report_parses_dotted_money_keeps_conv_rate_decimal():
    clean, errors = validate_daily_report(
        {"date": "2026-12-05", "rev_product": "1.234.567", "ad_cost": "977,000", "conv_rate": "1.5"}
    )
    assert errors == {}
    assert clean["rev_product"] == 1234567
    assert clean["ad_cost"] == 977000
    assert clean["conv_rate"] == 1.5


def test_pricing_parses_dotted_money_keeps_pct_decimal():
    clean, errors = validate_pricing_payload(
        {
            "name": "Bốt",
            "cost_price": "90.000",
            "selling_price": "249.000",
            "voucher_cap": "50.000",
            "tax_rate_pct": "1.5",
        }
    )
    assert errors == {}
    assert clean["cost_price"] == 90000
    assert clean["selling_price"] == 249000
    assert clean["voucher_cap"] == 50000
    assert clean["tax_rate"] == 0.015

    clean, errors = validate_settings_payload(
        {"voucher_cap": "50.000", "pi_ship": "2.700", "tax_rate_pct": "1.5"}
    )
    assert errors == {}
    assert clean["voucher_cap"] == "50000"
    assert clean["pi_ship"] == "2700"
    assert clean["tax_rate"] == "0.015"


def test_product_form_parses_dotted_money_keeps_rate_decimal():
    data = {
        "name": "Rơ le",
        "selling_price": "249.000",
        "cost_price": "90,000",
        "packaging_cost": "3.000",
        "platform_fee_rate": "1.5",
    }
    assert validate_product(data) == {}
    payload = payload_from_input(data)
    assert payload["selling_price"] == 249000
    assert payload["cost_price"] == 90000
    assert payload["packaging_cost"] == 3000
    assert payload["platform_fee_rate"] == 1.5


def test_affiliate_parses_dotted_money():
    clean, errors = validate_affiliate_payload(
        {
            "product_name": "Link",
            "commission_estimated": "1.234.000",
            "commission_received": "977.000",
            "commission_rate": "7,5",
        }
    )
    assert errors == {}
    assert clean["commission_estimated"] == 1234000
    assert clean["commission_received"] == 977000
    assert clean["commission_rate"] == 7.5


# ------------------------------ giao diện ------------------------------


def test_base_has_shared_money_binder():
    base = _read("base.html")
    assert "function fmtThousand" in base
    assert "function unformatMoney" in base
    assert "function bindMoneyInputs" in base
    assert "DOMContentLoaded" in base
    # dấu chấm ngăn cách nghìn, không phải dấu phẩy
    assert 'replace(/\\B(?=(\\d{3})+(?!\\d))/g, ".")' in base


def test_gmv_money_inputs_use_money_class():
    gmv = _read("gmv.html")
    assert '<input type="text" inputmode="numeric" id="fRevenue" class="input money"' in gmv
    assert '<input type="text" inputmode="numeric" id="fCost" class="input money"' in gmv
    # gửi lên bỏ dấu chấm; bấm Sửa hiện lại có dấu chấm
    assert "unformatMoney(fRevenue.value)" in gmv
    assert "unformatMoney(fCost.value)" in gmv
    assert "fmtThousand(e.revenue_vnd)" in gmv
    assert "fmtThousand(e.ad_cost)" in gmv
    # ô đếm số lượng không đổi
    assert '<input type="number" id="fViews"' in gmv


def test_product_and_affiliate_money_inputs_use_money_class():
    form = _read("product_form.html")
    for field in ("selling_price", "cost_price", "packaging_cost", "shipping_seller", "other_cost"):
        assert f'name="{field}" inputmode="numeric" class="input money"' in form
    # ô % không gắn money
    assert 'name="platform_fee_rate" inputmode="decimal"' in form

    affiliate = _read("affiliate.html")
    for field in ("commission_estimated", "commission_received"):
        assert f'name="{field}" inputmode="numeric" class="input money"' in affiliate


def test_pricing_daily_no_duplicate_money_helpers():
    for name in ("pricing.html", "daily.html"):
        html = _read(name)
        assert "function fmtThousand" not in html
        assert "function unformatMoney" not in html
        assert "function bindMoneyInputs" not in html
        # vẫn đọc số qua unformatMoney dùng chung khi gửi
        assert "unformatMoney(" in html
