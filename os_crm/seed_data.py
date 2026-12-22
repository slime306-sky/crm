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
}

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
