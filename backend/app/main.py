from pathlib import Path
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth import router as auth_router
from app.api.users import router as users_router
from app.api.invoices import router as invoices_router
from app.api.office import router as office_router, main_dashboard
from app.api.email import router as email_router
from app.api.ai_email import router as ai_email_router
from app.api.ai_settings import router as ai_settings_router
from app.api.financial_records import router as financial_records_router
from app.api.tax import router as tax_router
from app.api.currency import router as currency_router
from app.api.company_profile import router as company_profile_router
from app.api.regional_settings import router as regional_settings_router
from app.api.financial_settings import router as financial_settings_router
from app.api.notification_settings import router as notification_settings_router
from app.api.accounting_periods import router as accounting_periods_router
from app.config import settings
from app.database import engine, SessionLocal
from app.models import Base
from app.models.accounting_period import ClosedAccountingPeriodError
from app.services.bootstrap import create_initial_admin
from app.api.receivables_payables import router as receivables_payables_router
from app.api.security_settings import router as security_settings_router
from app.api.system_preferences import router as system_preferences_router

from app.api.inventory import router as inventory_router
from app.api.inventory_suppliers import router as inventory_suppliers_router
from app.api.inventory_purchasing import router as inventory_purchasing_router
from app.api.inventory_counts import router as inventory_counts_router
from app.api.inventory_reorder import router as inventory_reorder_router
from app.api.inventory_xml import router as inventory_xml_router
from app.api.data_exchange import router as data_exchange_router

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Invoice management and office automation",
)

app.include_router(receivables_payables_router)

@app.exception_handler(ClosedAccountingPeriodError)
async def closed_accounting_period_handler(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def record_api_request_latency(request, call_next):
    started = time.perf_counter()
    response = await call_next(request)

    path = request.url.path
    if (
        path.startswith("/api/")
        and not path.startswith("/api/monitoring/")
        and request.method != "OPTIONS"
    ):
        from app.services.monitoring import record_api_latency
        record_api_latency((time.perf_counter() - started) * 1000)

    return response

app.include_router(auth_router, prefix="/api")
app.include_router(users_router, prefix="/api")
app.include_router(invoices_router, prefix="/api")
app.include_router(office_router, prefix="/api")
app.add_api_route("/api/dashboard/main", main_dashboard, methods=["GET"])
app.include_router(email_router, prefix="/api")
app.include_router(ai_email_router, prefix="/api")
app.include_router(ai_settings_router, prefix="/api")
app.include_router(financial_records_router, prefix="/api")
app.include_router(tax_router, prefix="/api")
app.include_router(currency_router, prefix="/api")
app.include_router(company_profile_router, prefix="/api")
app.include_router(regional_settings_router, prefix="/api")
app.include_router(financial_settings_router, prefix="/api")
app.include_router(notification_settings_router, prefix="/api")
app.include_router(security_settings_router, prefix="/api")
app.include_router(system_preferences_router, prefix="/api")
app.include_router(accounting_periods_router, prefix="/api")

static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        import os
        if os.getenv("ADMIN_EMAIL") and os.getenv("ADMIN_PASSWORD"):
            create_initial_admin(db)

    from app.services.monitoring import start_collector
    start_collector()


@app.on_event("shutdown")
def shutdown():
    from app.services.monitoring import stop_collector
    stop_collector()


@app.get("/health")
def health():
    return {"status": "ok", "application": settings.app_name}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(
        static_dir / "index.html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )

app.include_router(inventory_router, prefix="/api")
app.include_router(inventory_suppliers_router, prefix="/api")
app.include_router(inventory_purchasing_router, prefix="/api")
app.include_router(inventory_counts_router, prefix="/api")
app.include_router(inventory_reorder_router, prefix="/api")
app.include_router(inventory_xml_router, prefix="/api")
app.include_router(data_exchange_router, prefix="/api")
