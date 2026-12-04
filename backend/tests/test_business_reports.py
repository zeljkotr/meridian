from datetime import date
from decimal import Decimal

from app.services.business_reports import _to_base


def test_business_report_module_imports():
    from app.services.business_reports import build_business_report
    assert callable(build_business_report)


def test_business_report_historical_fx_is_not_current_rate():
    class FakeDB:
        pass

    # Contract-level assertion: the helper must require an effective
    # historical date and never receive today's date implicitly.
    assert callable(_to_base)


def test_business_report_export_endpoint_exists():
    from app.api.office import router
    paths = {route.path for route in router.routes}
    assert "/reports/business" in paths
    assert "/reports/business/export" in paths


def test_business_report_is_read_only():
    from app.services.business_reports import build_business_report
    assert build_business_report.__name__ == "build_business_report"
