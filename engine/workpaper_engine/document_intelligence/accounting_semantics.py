"""Milestone 88: Explainable Accounting Semantics Engine.

Recognizes core GAAP/accounting statement semantics without inventing
classifications when labels are ambiguous, and supports user-defined account
mapping overrides:
  - Assets (current / long-term), Liabilities (current / long-term), Equity
  - Revenue, Cost of Sales, Operating Expenses, Other Income/Expense
  - Accumulated Depreciation & Contra Accounts
  - Retained Earnings
  - Cash Flow classifications (operating, investing, financing)
  - Comparative periods, Budget vs Actual, Dollar & Percentage Variances
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any


@dataclass(frozen=True)
class AccountSemanticClassification:
    account_label: str
    category: str  # asset | liability | equity | revenue | cost_of_sales | operating_expense | other_income_expense | cash_flow | unclassified
    subcategory: str  # current_asset | long_term_asset | contra_asset | current_liability | long_term_liability | retained_earnings | operating_cf | investing_cf | financing_cf | general | unclassified
    normal_balance: str  # debit | credit | unknown
    is_contra: bool
    is_accumulated_depreciation: bool
    confidence: float
    matched_rule: str
    requires_human_review: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "accountLabel": self.account_label,
            "category": self.category,
            "subcategory": self.subcategory,
            "normalBalance": self.normal_balance,
            "isContra": self.is_contra,
            "isAccumulatedDepreciation": self.is_accumulated_depreciation,
            "confidence": round(self.confidence, 3),
            "matchedRule": self.matched_rule,
            "requiresHumanReview": self.requires_human_review,
        }


_SEMANTIC_RULES: tuple[tuple[re.Pattern[str], str, str, str, bool, bool, str], ...] = (
    (re.compile(r"\baccumulated\s+depreciation\b|\baccum\.?\s*depr\.?\b", re.I), "asset", "contra_asset", "credit", True, True, "accumulated_depreciation_contra"),
    (re.compile(r"\ballowance\s+for\s+(?:doubtful|credit)|treasury\s+stock|sales\s+returns|sales\s+discounts|accumulated\s+amortization", re.I), "asset", "contra_account", "credit", True, False, "contra_account_pattern"),
    (re.compile(r"\bretained\s+earnings\b|\baccumulated\s+deficit\b", re.I), "equity", "retained_earnings", "credit", False, False, "retained_earnings"),
    (re.compile(r"\bcash\s+(?:flows?\s+)?from\s+operating|operating\s+activities", re.I), "cash_flow", "operating_cf", "unknown", False, False, "cash_flow_operating"),
    (re.compile(r"\bcash\s+(?:flows?\s+)?from\s+investing|investing\s+activities|capital\s+expenditures", re.I), "cash_flow", "investing_cf", "unknown", False, False, "cash_flow_investing"),
    (re.compile(r"\bcash\s+(?:flows?\s+)?from\s+financing|financing\s+activities|dividends\s+paid", re.I), "cash_flow", "financing_cf", "unknown", False, False, "cash_flow_financing"),
    (re.compile(r"\bcash\b|\baccounts\s+receivable\b|\binventory\b|\bprepaid\b|\bshort[\s-]term\s+investments?\b|\bcurrent\s+assets?\b", re.I), "asset", "current_asset", "debit", False, False, "current_asset"),
    (re.compile(r"\bproperty,?\s*plant|equipment\b|\bgoodwill\b|\bintangible\b|\blong[\s-]term\s+investments?\b|\bright[\s-]of[\s-]use\b|\bnon[\s-]?current\s+assets?\b", re.I), "asset", "long_term_asset", "debit", False, False, "long_term_asset"),
    (re.compile(r"\baccounts\s+payable\b|\baccrued\b|\bunearned\s+revenue\b|\bdeferred\s+revenue\b|\bshort[\s-]term\s+debt\b|\bcurrent\s+portion\b|\bcurrent\s+liabilit", re.I), "liability", "current_liability", "credit", False, False, "current_liability"),
    (re.compile(r"\blong[\s-]term\s+debt\b|\bmortgage\s+payable\b|\bnotes?\s+payable\b|\blease\s+liabilit|\bdeferred\s+tax\s+liabilit|\bnon[\s-]?current\s+liabilit", re.I), "liability", "long_term_liability", "credit", False, False, "long_term_liability"),
    (re.compile(r"\bcommon\s+stock\b|\bpaid[\s-]in\s+capital\b|\bmembers?['’]?\s+equity\b|\bpartners?['’]?\s+capital\b|\bstockholders?['’]?\s+equity\b|\bowner['’]?s?\s+equity\b", re.I), "equity", "contributed_capital", "credit", False, False, "equity_capital"),
    (re.compile(r"\bcost\s+of\s+(?:goods\s+sold|sales|revenue)\b|\bcogs\b|\bdirect\s+(?:labor|materials)\b", re.I), "cost_of_sales", "cogs", "debit", False, False, "cost_of_sales"),
    (re.compile(r"\brevenue\b|\bsales\b|\bfee\s+income\b|\bservice\s+income\b|\bconsulting\s+fees?\b", re.I), "revenue", "operating_revenue", "credit", False, False, "revenue"),
    (re.compile(r"\binterest\s+(?:income|expense)\b|\bgain\s+on\s+sale\b|\bloss\s+on\s+sale\b|\bother\s+(?:income|expense)\b", re.I), "other_income_expense", "non_operating", "unknown", False, False, "other_income_expense"),
    (re.compile(r"\bexpense\b|\bsalaries\b|\bwages\b|\brent\b|\butilities\b|\binsurance\b|\bdepreciation\b|\bamortization\b|\bmarketing\b|\bprofessional\s+fees\b|\brepairs\b", re.I), "operating_expense", "opex", "debit", False, False, "operating_expense"),
)


def classify_account_semantics(
    label: str,
    *,
    user_mappings: dict[str, dict[str, str]] | None = None,
) -> AccountSemanticClassification:
    """Classify an accounting line item explainably; NEVER invent a class for vague labels."""
    clean = " ".join((label or "").split()).strip()
    if not clean:
        return AccountSemanticClassification("", "unclassified", "unclassified", "unknown", False, False, 0.0, "empty_label", True)

    # 1. Explicit user-defined mapping always wins!
    if user_mappings:
        for k, mapping in user_mappings.items():
            if k.strip().lower() == clean.lower():
                return AccountSemanticClassification(
                    account_label=clean,
                    category=mapping.get("category", "unclassified"),
                    subcategory=mapping.get("subcategory", "user_mapped"),
                    normal_balance=mapping.get("normalBalance", "unknown"),
                    is_contra=bool(mapping.get("isContra", False)),
                    is_accumulated_depreciation=bool(mapping.get("isAccumulatedDepreciation", False)),
                    confidence=1.0,
                    matched_rule=f"user_mapping:{k}",
                    requires_human_review=False,
                )

    for pat, cat, sub, nb, is_c, is_ad, rule_name in _SEMANTIC_RULES:
        if pat.search(clean):
            return AccountSemanticClassification(
                account_label=clean,
                category=cat,
                subcategory=sub,
                normal_balance=nb,
                is_contra=is_c,
                is_accumulated_depreciation=is_ad,
                confidence=0.92,
                matched_rule=rule_name,
                requires_human_review=False,
            )

    # Ambiguous / unclear label -> refuse to invent a classification!
    return AccountSemanticClassification(
        account_label=clean,
        category="unclassified",
        subcategory="unclassified",
        normal_balance="unknown",
        is_contra=False,
        is_accumulated_depreciation=False,
        confidence=0.0,
        matched_rule="insufficient_semantic_evidence",
        requires_human_review=True,
    )


def analyze_comparative_and_budget_columns(headers: list[str]) -> dict[str, Any]:
    """Identify comparative periods, Budget vs Actual columns, and Dollar/Percent variance columns."""
    periods: list[dict[str, Any]] = []
    budget_cols: list[int] = []
    actual_cols: list[int] = []
    dollar_var_cols: list[int] = []
    pct_var_cols: list[int] = []

    for idx, h in enumerate(headers):
        s = (h or "").strip()
        low = s.lower()
        if re.search(r"\bbudget\b|\bplan\b|\bforecast\b", low):
            budget_cols.append(idx)
        if re.search(r"\bactual\b", low):
            actual_cols.append(idx)
        if ("%" in s or "pct" in low or "percent" in low) and any(k in low for k in ("var", "chg", "change", "diff", "%")):
            pct_var_cols.append(idx)
        elif any(k in low for k in ("variance", "change", "diff", "$ var")):
            dollar_var_cols.append(idx)
        m_yr = re.search(r"\b((?:FY\s*)?20\d{2}|Q[1-4]\s*20\d{2})\b", s, flags=re.I)
        if m_yr:
            periods.append({"colIndex": idx, "header": s, "period": m_yr.group(1).upper()})

    return {
        "comparativePeriods": periods,
        "isComparative": len(periods) >= 2,
        "isBudgetVsActual": bool(budget_cols and (actual_cols or periods)),
        "budgetCols": budget_cols,
        "actualCols": actual_cols,
        "dollarVarianceCols": dollar_var_cols,
        "percentVarianceCols": pct_var_cols,
    }


def compute_exact_variance(actual: Decimal, baseline: Decimal) -> dict[str, str | None]:
    """Compute exact Decimal dollar variance and percentage variance without binary float drift."""
    dollar_var = (actual - baseline).quantize(Decimal("0.01"))
    if baseline == 0:
        pct_var = None
    else:
        pct_var = str(((dollar_var / abs(baseline)) * Decimal("100")).quantize(Decimal("0.01")))
    return {"dollarVariance": str(dollar_var), "percentVariance": pct_var}
