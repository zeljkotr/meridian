"""Central registry for MERIDIAN Universal XML data exchange."""

FORMAT_NAME = "MERIDIAN-UNIVERSAL-XML"
FORMAT_VERSION = "1.0"
ROOT_ELEMENT = "meridian-data-exchange"

CATEGORIES = {
    "company_profile": {
        "label": "Company Profile",
        "models": ["CompanyProfile"],
        "dependencies": [],
        "shared": True,
    },
    "workspace_settings": {
        "label": "Business and Workspace Settings",
        "models": [
            "WorkspaceFinancialSettings",
            "WorkspaceRegionalSettings",
            "WorkspaceSystemPreferences",
        ],
        "dependencies": [],
        "shared": True,
    },
    "customers": {
        "label": "Customers",
        "models": ["OfficeRecord"],
        "kind": "customers",
        "dependencies": [],
    },
    "leads": {
        "label": "CRM and Leads",
        "models": ["OfficeRecord"],
        "kind": "leads",
        "dependencies": ["customers"],
    },
    "tasks": {
        "label": "Tasks",
        "models": ["OfficeRecord"],
        "kind": "tasks",
        "dependencies": ["customers"],
    },
    "documents": {
        "label": "Business Documents",
        "models": ["OfficeRecord"],
        "kind": "documents",
        "dependencies": ["customers", "document_templates"],
    },
    "document_templates": {
        "label": "Document Templates",
        "models": ["OfficeRecord"],
        "kind": "document_templates",
        "dependencies": [],
    },
    "inventory_catalog": {
        "label": "Inventory Catalog and Suppliers",
        "models": [
            "InventorySupplier",
            "InventoryProduct",
            "InventoryProductSupplier",
        ],
        "dependencies": [],
    },
    "inventory_warehouses": {
        "label": "Warehouses and Storage Locations",
        "models": [
            "InventoryWarehouse",
            "InventoryWarehouseZone",
            "InventoryWarehouseBin",
        ],
        "dependencies": ["inventory_catalog"],
    },
    "inventory_stock": {
        "label": "Stock and Stock Movements",
        "models": [
            "InventoryStockBalance",
            "InventoryBinStockBalance",
            "InventoryStockMovement",
            "InventoryStockReservation",
        ],
        "dependencies": ["inventory_catalog", "inventory_warehouses"],
    },
    "inventory_purchasing": {
        "label": "Purchase Orders",
        "models": [
            "InventoryPurchaseOrder",
            "InventoryPurchaseOrderLine",
        ],
        "dependencies": ["inventory_catalog", "inventory_warehouses"],
    },
    "inventory_receiving": {
        "label": "Goods Receipts",
        "models": [
            "InventoryGoodsReceipt",
            "InventoryGoodsReceiptLine",
        ],
        "dependencies": ["inventory_purchasing", "inventory_warehouses"],
    },
    "inventory_counts": {
        "label": "Stock Counts",
        "models": [
            "InventoryStockCount",
            "InventoryStockCountLine",
        ],
        "dependencies": ["inventory_catalog", "inventory_warehouses"],
    },
    "financial_records": {
        "label": "Income, Expenses and Financial Records",
        "models": ["FinancialRecord", "FinancialRecordPayment"],
        "dependencies": ["invoices"],
        "attachments": True,
    },
    "invoices": {
        "label": "Invoices, Payments, Refunds and Advances",
        "models": [
            "Invoice",
            "InvoicePayment",
            "InvoiceRefund",
            "InvoiceCreditNote",
            "InvoiceAdvance",
            "InvoiceAdvanceAllocation",
            "InvoiceAdvanceRefund",
        ],
        "dependencies": [],
        "attachments": True,
    },
    "banking": {
        "label": "Bank Accounts, Transactions and Reconciliations",
        "models": [
            "BankAccount",
            "BankTransaction",
            "BankReconciliation",
        ],
        "dependencies": ["financial_records"],
    },
    "accounting_periods": {
        "label": "Accounting Periods",
        "models": ["AccountingPeriod"],
        "dependencies": ["financial_records", "invoices", "banking"],
        "special_handling": "Closed periods require protected import handling.",
    },
    "tax_configuration": {
        "label": "Tax Jurisdictions, Categories, Rates, Rules and Registrations",
        "models": [
            "TaxJurisdiction",
            "TaxCategory",
            "TaxRate",
            "TaxRule",
            "TaxRegistration",
            "TaxTransaction",
        ],
        "dependencies": ["invoices", "financial_records"],
    },
    "currency": {
        "label": "Currency Settings and Exchange Rates",
        "models": ["CurrencySettings", "CurrencyRate"],
        "dependencies": [],
    },
}

# Never export or import credentials, authentication data, email data,
# audit history, integration secrets, or internal user identifiers.
EXCLUDED_MODELS = {
    "User",
    "UserMFA",
    "UserAISettings",
    "EmailAccount",
    "EmailFolderItem",
    "InvoiceAuditEvent",
    "InvoiceAdvanceAuditEvent",
    "FinancialRecordAuditEvent",
    "BankAuditEvent",
    "TaxAuditEvent",
    "AccountingPeriodAudit",
    "TaxIntegration",
    "WorkspaceSecuritySettings",
    "WorkspaceNotificationSettings",
}

EXCLUDED_OFFICE_KINDS = {"emails"}


def get_category_registry():
    """Return public category metadata without exposing internal model objects."""
    return {
        key: {
            "label": value["label"],
            "dependencies": list(value["dependencies"]),
            "shared": value.get("shared", False),
            "attachments": value.get("attachments", False),
            "special_handling": value.get("special_handling"),
        }
        for key, value in CATEGORIES.items()
    }


def resolve_category_order(selected):
    """Resolve dependencies and return a deterministic import/export order."""
    selected = set(selected)
    unknown = selected - CATEGORIES.keys()
    if unknown:
        raise ValueError(
            "Unknown data exchange categories: " + ", ".join(sorted(unknown))
        )

    resolved = set()

    def visit(category, trail):
        if category in trail:
            raise ValueError("Circular category dependency detected.")
        if category in resolved:
            return
        for dependency in CATEGORIES[category]["dependencies"]:
            visit(dependency, trail | {category})
            resolved.add(dependency)
        resolved.add(category)

    for category in sorted(selected):
        visit(category, set())

    return [
        category for category in CATEGORIES
        if category in resolved
    ]
