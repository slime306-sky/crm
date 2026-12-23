"""Reference values from the CRM inquiry brief. Codes keep the source spelling verbatim."""

LOOKUPS: dict[str, list[str]] = {
    "TYPE": ["NA", "NEW", "RUNNING"],
    "LOCATION": ["NA", "LOCAL", "OUTSIDE"],
    "CATEGORY": ["NA", "MARKETING", "SALES", "SERVICE", "TRAINING", "ACCOUNT", "OTHER"],
    "ACTIVITY": [
        "NA",
        "IDEAL",
        "DEMO",
        "FIELD VISIT",
        "SITE INSPECTION",
        "INSTALLATION",
        "EXEBITION",
        "COMPAINT",
        "WORK AT OFFICE",
        "PAYMENT COLLECTION",
        "OTHER",
    ],
    "FOLLOWUP_ACTION": [
        "NA",
        "CALL",
        "WHATSAPP / MSG",
        "EMAIL",
        "FORMAL VISIT",
        "SCHEDUAL MEETING",
    ],
    "RESPONSE": ["NA", "COLD", "WARM", "HOT", "NOT INTERESTED", "NOT RESPONCED"],
    "SOURCE": [
        "NA",
        "SELF GENERATED",
        "AFILIATED",
        "REFERENCED-SELF",
        "REFERENCED-AFF",
        "OFFICE DATA",
        "COLLEAGUE'S CALL",
    ],
    "APPLICATION_TYPE": [
        "NA",
        "RECIDENTIAL",
        "COMMERCIAL",
        "AGRICULTURE",
        "INDUSTRIAL",
        "GOVERNMENT",
    ],
    "CLOSE_REASON": [
        "COST",
        "SERVICE",
        "DELIVERY TIMMING",
        "FINANCE",
        "NOT INTERESTED",
        "GOES TO OTHER PRODUCT",
        "SATISFACTION",
    ],
    "UNIT": ["NOS", "SET", "INCH", "INCHES"],
    "CHANNEL": ["CALL", "WHATSAPP_MSG", "EMAIL", "VISIT", "MEETING"],
    "COMPLAINT_CHANNEL": ["PHONE", "EMAIL", "IN PERSON", "WHATSAPP", "VISIT", "OTHER"],
}

# code, name, complaint_type, requires_sale (seed suggestions; managers configure the rest)
COMPLAINT_CATEGORIES: list[tuple[str, str, str, bool]] = [
    ("FUNCTIONAL_DEFECT", "Functional defect", "PRODUCT", True),
    ("INSTALLATION_ISSUE", "Installation issue", "PRODUCT", True),
    ("MISSING_DAMAGED", "Missing or damaged item", "PRODUCT", True),
    ("WRONG_PRODUCT", "Wrong product delivered", "SALES", True),
    ("DELIVERY_DELAY", "Delivery delay", "SALES", True),
    ("BILLING", "Billing discrepancy", "SALES", True),
    ("OTHER", "Other", "SALES", False),
]

PRODUCTS: list[tuple[str, str]] = [
    ("AAA", "LOW DUTY"),
    ("BBB", "MEDIUM DUTY"),
    ("CCC", "HEAVY DUTY"),
]


def lookup_rows() -> list[dict[str, object]]:
    return [
        {"group": group, "code": code, "label": code, "sort_order": index, "is_active": True}
        for group, codes in LOOKUPS.items()
        for index, code in enumerate(codes)
    ]


def product_rows() -> list[dict[str, object]]:
    return [
        {"name": name, "duty": duty, "allowed_units": list(LOOKUPS["UNIT"]), "is_active": True}
        for name, duty in PRODUCTS
    ]


def complaint_category_rows() -> list[dict[str, object]]:
    return [
        {
            "code": code,
            "name": name,
            "complaint_type": kind,
            "product_scope": "ALL",
            "requires_sale": requires_sale,
            "is_active": True,
        }
        for code, name, kind, requires_sale in COMPLAINT_CATEGORIES
    ]


def settings_row() -> dict[str, object]:
    return {"id": 1, "auto_assignment_enabled": True, "version": 1}
