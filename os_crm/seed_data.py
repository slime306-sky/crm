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


DEFAULT_QUOTATION_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{{ document_title }}</title></head>
<body>
  <header>
    <h1>{{ company.name }}</h1>
    <p>{{ company.address }} | {{ company.email }} | {{ company.phone }}</p>
    <h2>QUOTATION {{ document_number }} (Rev {{ revision_no }})</h2>
    {% if is_draft %}<div class="watermark">DRAFT / NOT VALID FOR CUSTOMER DELIVERY</div>{% endif %}
  </header>
  <section class="meta">
    <p>Customer: {{ billing.name }} ({{ billing.customer_no }})</p>
    <p>Address: {{ billing.billing_address }}</p>
    <p>Currency: {{ currency }} | Valid Until: {{ valid_until }}</p>
  </section>
  <table>
    <thead>
      <tr>
        <th>#</th><th>Item</th><th>Qty</th><th>Unit</th>
        <th>Base</th><th>Rate</th><th>Tax %</th><th>Total</th>
      </tr>
    </thead>
    <tbody>
    {% for line in line_items %}
      <tr>
        <td>{{ loop.index }}</td>
        <td>{{ line.description_snapshot }}</td>
        <td>{{ line.quantity }}</td>
        <td>{{ line.unit_code }}</td>
        <td>{{ line.base_unit_price }}</td>
        <td>{{ line.agreed_unit_price }}</td>
        <td>{{ line.tax_rate_snapshot }}%</td>
        <td>{{ line.line_total }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  <section class="totals">
    <p>Subtotal: {{ subtotal }} | Discount: {{ discount_total }} | Tax: {{ tax_total }}</p>
    <p><strong>Grand Total: {{ currency }} {{ grand_total }}</strong></p>
  </section>
  <footer>
    <p>Terms: {{ payment_terms }}</p>
  </footer>
</body>
</html>
"""

DEFAULT_INVOICE_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>{{ document_title }}</title></head>
<body>
  <header>
    <h1>{{ company.name }}</h1>
    <p>{{ company.address }} | Tax ID: {{ company.tax_id }}</p>
    <h2>TAX INVOICE {{ document_number }} (Rev {{ revision_no }})</h2>
    {% if is_draft %}<div class="watermark">DRAFT / NOT VALID FOR CUSTOMER DELIVERY</div>{% endif %}
  </header>
  <section class="meta">
    <p>Bill To: {{ billing.name }} ({{ billing.customer_no }}) | Tax ID: {{ billing.tax_id }}</p>
    <p>Address: {{ billing.billing_address }}</p>
    <p>Invoice Date: {{ invoice_date }} | Due Date: {{ due_date }} | Order Ref: {{ order_id }}</p>
  </section>
  <table>
    <thead>
      <tr><th>#</th><th>Item</th><th>Qty</th><th>Unit</th><th>Rate</th><th>Discount</th><th>Tax</th><th>Total</th></tr>
    </thead>
    <tbody>
    {% for line in line_items %}
      <tr>
        <td>{{ loop.index }}</td>
        <td>{{ line.description_snapshot }}</td>
        <td>{{ line.quantity }}</td>
        <td>{{ line.unit_code }}</td>
        <td>{{ line.agreed_unit_price }}</td>
        <td>{{ line.line_discount_amount }}</td>
        <td>{{ line.tax_amount }}</td>
        <td>{{ line.line_total }}</td>
      </tr>
    {% endfor %}
    </tbody>
  </table>
  <section class="totals">
    <p>Subtotal: {{ subtotal }} | Discount: {{ discount_total }} | Tax: {{ tax_total }}</p>
    <p><strong>Grand Total: {{ currency }} {{ grand_total }}</strong></p>
  </section>
  <footer>
    <p>Payment Terms: {{ payment_terms }}</p>
  </footer>
</body>
</html>
"""

DEFAULT_PLACEHOLDERS = [
    "document_title",
    "document_number",
    "revision_no",
    "is_draft",
    "company",
    "billing",
    "currency",
    "valid_until",
    "invoice_date",
    "due_date",
    "order_id",
    "line_items",
    "subtotal",
    "discount_total",
    "tax_total",
    "grand_total",
    "payment_terms",
]

DEFAULT_QUOTATION_BANDS: list[dict[str, object]] = [
    {
        "rule_code": "AUTO_0_TO_5",
        "sort_order": 1,
        "lower_bound": "0.00",
        "upper_bound": "5.00",
        "lower_inclusive": True,
        "upper_inclusive": True,
        "auto_approve": True,
        "route_steps": [],
    },
    {
        "rule_code": "L1_L2_5_TO_10",
        "sort_order": 2,
        "lower_bound": "5.00",
        "upper_bound": "10.00",
        "lower_inclusive": False,
        "upper_inclusive": True,
        "auto_approve": False,
        "route_steps": [
            {
                "role_scope": "SALES_MANAGER",
                "required_permission": "crm.quotation.approve.l1",
                "min_role_level": 0,
            },
            {
                "role_scope": "DEPARTMENT_HEAD",
                "required_permission": "crm.quotation.approve.l2",
                "min_role_level": 0,
            },
        ],
    },
    {
        "rule_code": "L1_L3_10_TO_15",
        "sort_order": 3,
        "lower_bound": "10.00",
        "upper_bound": "15.00",
        "lower_inclusive": False,
        "upper_inclusive": True,
        "auto_approve": False,
        "route_steps": [
            {
                "role_scope": "SALES_MANAGER",
                "required_permission": "crm.quotation.approve.l1",
                "min_role_level": 0,
            },
            {
                "role_scope": "DEPARTMENT_HEAD",
                "required_permission": "crm.quotation.approve.l2",
                "min_role_level": 0,
            },
            {
                "role_scope": "FINANCE",
                "required_permission": "crm.quotation.approve.finance",
                "min_role_level": 0,
            },
        ],
    },
    {
        "rule_code": "L1_L4_15_TO_25",
        "sort_order": 4,
        "lower_bound": "15.00",
        "upper_bound": "25.00",
        "lower_inclusive": False,
        "upper_inclusive": True,
        "auto_approve": False,
        "route_steps": [
            {
                "role_scope": "SALES_MANAGER",
                "required_permission": "crm.quotation.approve.l1",
                "min_role_level": 0,
            },
            {
                "role_scope": "DEPARTMENT_HEAD",
                "required_permission": "crm.quotation.approve.l2",
                "min_role_level": 0,
            },
            {
                "role_scope": "FINANCE",
                "required_permission": "crm.quotation.approve.finance",
                "min_role_level": 0,
            },
            {
                "role_scope": "EXECUTIVE",
                "required_permission": "crm.quotation.approve.executive",
                "min_role_level": 0,
            },
        ],
    },
]

DEFAULT_INVOICE_ROUTE: list[dict[str, object]] = [
    {
        "role_scope": "FINANCE",
        "required_permission": "crm.invoice.approve",
        "min_role_level": 0,
    }
]
