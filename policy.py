"""Policy step: plain code applies the company rules to the extracted facts.

The AI never decides. It only supplies facts, so every decision can be traced to a
rule below and tested without calling the AI. Rule numbers refer to policy.md.

Priority when several rules apply:
  1. credit note or duplicate  -> MANUAL_REVIEW (the policy says so explicitly)
  2. a broken rule             -> REJECTED
  3. over 200 EUR or any doubt -> MANUAL_REVIEW
  4. otherwise                 -> APPROVED
"""
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from models import Category, Claim, Decision, Extraction, Result, TransportType

MEAL_LIMIT = Decimal("30")
CLIENT_MEAL_LIMIT = Decimal("80")
NIGHT_LIMIT = Decimal("120")
PURCHASE_LIMIT = Decimal("200")
TOLERANCE = Decimal("0.01")
NIGHT_HOURS = (22, 6)  # taxi rides from 22:00 to 05:59 are checked by a person
PURCHASES = (Category.EQUIPMENT, Category.SOFTWARE, Category.SERVICES)


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def totals_by_category(doc: Extraction) -> dict[Category, Decimal]:
    totals: dict[Category, Decimal] = defaultdict(Decimal)
    for item in doc.line_items:
        totals[item.category] += money(item.amount)
    return totals


def main_category(doc: Extraction) -> Category:
    """The category with the largest total amount (abs() is for credit notes)."""
    totals = totals_by_category(doc)
    return max(totals, key=lambda c: abs(totals[c])) if totals else Category.OTHER


def document_amount_eur(doc: Extraction) -> Decimal | None:
    if doc.currency.upper() == "EUR":
        return money(doc.total)
    return money(doc.total_eur) if doc.total_eur is not None else None


def decide(claim: Claim, doc: Extraction, duplicate_ids: list[int]) -> Result:
    category = main_category(doc)
    amount = document_amount_eur(doc)

    def result(decision: Decision, reasons: list[str]) -> Result:
        return Result(
            id=claim.id,
            category=category,
            amount_eur=money(claim.amount_eur) if amount is None else amount,
            decision=decision,
            reasoning=" ".join(reasons),
        )

    routed = _explicit_review(claim, doc, amount, duplicate_ids)
    if routed:
        return result(Decision.MANUAL_REVIEW, routed)

    # Without reliable data no rule can be applied safely.
    unreliable = _unreliable_data(doc, amount)
    if unreliable:
        return result(Decision.MANUAL_REVIEW, unreliable)

    broken = _broken_rules(claim, doc, category, amount)
    if broken:
        return result(Decision.REJECTED, broken)

    doubts = _doubts(doc, category)
    if doubts:
        return result(Decision.MANUAL_REVIEW, doubts)

    return result(Decision.APPROVED, [_approval_reason(doc, category, amount)])


def _explicit_review(claim, doc, amount, duplicate_ids) -> list[str]:
    reasons = []
    if doc.is_credit_note or claim.amount_eur < 0 or (amount is not None and amount < 0):
        reasons.append(
            f"This is a credit note ({doc.vendor}). Check that the original purchase "
            "was reimbursed and that the refund is deducted."
        )
    if duplicate_ids:
        others = ", ".join(str(i) for i in duplicate_ids)
        reasons.append(
            f"The same document ({doc.vendor}, no. {doc.document_number or 'unknown'}) is "
            f"also attached to claim {others}. Check which claim is valid and pay only once."
        )
    return reasons


def _unreliable_data(doc, amount) -> list[str]:
    if not doc.readable or not doc.line_items:
        return ["The document could not be read reliably. Check its items and total by hand."]
    if amount is None:
        return [
            f"The document is in {doc.currency} and shows no EUR amount. "
            "Check the exchange rate and the amount in EUR."
        ]
    items_sum = sum(money(item.amount) for item in doc.line_items)
    if abs(items_sum - money(doc.total)) > TOLERANCE:
        return [
            f"The items add up to {items_sum}, but the total is {money(doc.total)} "
            f"{doc.currency}. Check the items and total on the document."
        ]
    return []


def _broken_rules(claim, doc, category, amount) -> list[str]:
    reasons = []
    totals = totals_by_category(doc)

    alcohol = [i.description for i in doc.line_items if i.is_alcohol]
    if alcohol:  # rule 5
        reasons.append(f"Alcohol is not reimbursed: {', '.join(alcohol)}.")

    personal = [i.description for i in doc.line_items if i.is_personal and not i.is_alcohol]
    if personal:  # rule 6
        reasons.append(f"Personal expenses are not reimbursed: {', '.join(personal)}.")

    if abs(money(claim.amount_eur) - amount) > TOLERANCE:  # rule 8
        reasons.append(
            f"The claim is for {money(claim.amount_eur)} EUR, but the document shows "
            f"{amount} EUR."
        )

    meal = totals.get(Category.MEAL, Decimal(0))
    is_client_meal = doc.is_client_meal and bool(doc.client_name)
    if meal > (CLIENT_MEAL_LIMIT if is_client_meal else MEAL_LIMIT):  # rule 1
        if is_client_meal:
            reasons.append(
                f"The meal with client {doc.client_name} costs {meal} EUR, over the "
                f"{CLIENT_MEAL_LIMIT} EUR limit."
            )
        elif doc.is_client_meal:
            reasons.append(
                f"The meal costs {meal} EUR and the client's name is not stated, so the "
                f"{MEAL_LIMIT} EUR limit applies."
            )
        else:
            reasons.append(f"The meal costs {meal} EUR, over the {MEAL_LIMIT} EUR limit.")

    per_night = _price_per_night(doc)
    if per_night is not None and per_night > NIGHT_LIMIT:  # rule 3
        reasons.append(
            f"Accommodation costs {per_night} EUR per night, over the "
            f"{NIGHT_LIMIT} EUR limit."
        )

    # Rules 2 and 7. Public transport is always approved, so it needs no purpose.
    is_public = category is Category.TRANSPORT and doc.transport_type is TransportType.PUBLIC
    if not doc.has_business_purpose and not is_public:
        reasons.append(f"There is no clear business purpose. {doc.purpose_note}")
    return reasons


def _doubts(doc, category) -> list[str]:
    reasons = []
    totals = totals_by_category(doc)

    purchases = sum((totals.get(c, Decimal(0)) for c in PURCHASES), Decimal(0))
    if purchases > PURCHASE_LIMIT:  # rule 4
        reasons.append(
            f"Equipment, software and services cost {purchases} EUR, over the "
            f"{PURCHASE_LIMIT} EUR limit for automatic approval. "
            "Check that the purchase was needed and agreed in advance."
        )
    if totals.get(Category.ACCOMMODATION) and not doc.nights:
        reasons.append("The number of nights is not clear. Check the price per night.")

    if category is Category.TRANSPORT:
        if doc.transport_type is TransportType.TAXI and _is_night(doc.document_time):
            reasons.append(
                f"The taxi ride was at {doc.document_time} on {doc.document_date}, which is "
                "unusual for business. Check with the employee what the ride was for."
            )
        elif doc.transport_type not in (TransportType.TAXI, TransportType.PUBLIC):
            reasons.append(
                "The policy covers only public transport and taxi. "
                "Check whether this type of transport can be reimbursed."
            )
    if category is Category.OTHER:
        reasons.append(
            "The expense fits no category with a policy rule. Check whether it is allowed."
        )
    if not doc.matches_description:
        note = doc.mismatch_note or "The purchase looks different."
        reasons.append(f"The document does not match the claim description. {note} "
                       "Check that the right document is attached.")
    return reasons


def _price_per_night(doc) -> Decimal | None:
    """Only room costs count, not dinner or parking on the same invoice."""
    rooms = totals_by_category(doc).get(Category.ACCOMMODATION)
    return money(rooms / doc.nights) if rooms and doc.nights else None


def _is_night(time: str | None) -> bool:
    try:
        hour = int((time or "").split(":")[0])
    except ValueError:
        return False
    return hour >= NIGHT_HOURS[0] or hour < NIGHT_HOURS[1]


def _approval_reason(doc, category, amount) -> str:
    if category is Category.MEAL:
        if doc.is_client_meal and doc.client_name:
            rule = (f"Meal with client {doc.client_name}, within the "
                    f"{CLIENT_MEAL_LIMIT} EUR limit")
        else:
            rule = f"Meal within the {MEAL_LIMIT} EUR limit"
    elif category is Category.TRANSPORT:
        rule = ("Taxi ride with a business purpose"
                if doc.transport_type is TransportType.TAXI
                else "Public transport is always approved")
    elif category is Category.ACCOMMODATION:
        rule = (f"Accommodation at {_price_per_night(doc)} EUR per night, within the "
                f"{NIGHT_LIMIT} EUR limit")
    else:
        rule = (f"{category.value.capitalize()} purchase within the "
                f"{PURCHASE_LIMIT} EUR limit")
    return f"{rule}. The claim matches the document from {doc.vendor} ({amount} EUR)."
