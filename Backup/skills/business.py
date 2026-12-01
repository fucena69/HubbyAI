"""3D printing business help: price quotes and marketing drafts."""
import json
import os
import re
from datetime import datetime
from pathlib import Path

NAME = "Business helper"
EXAMPLES = ["open my rates", "quote 50 grams, 3 hours",
            "draft a Facebook post about custom enclosures"]

BASE = Path(__file__).resolve().parent.parent
RATES_FILE = BASE / "business_rates.json"
DRAFTS = BASE / "drafts"

# null means "not filled in yet". Hubby won't quote until all are numbers.
BLANK_RATES = {
    "filament_php_per_kg": None,
    "printer_average_watts": None,
    "electricity_php_per_kwh": None,
    "labor_php_per_hour": None,
    "labor_minutes_per_piece": None,
    "failure_buffer_percent": None,
    "markup_percent": None,
}
if not RATES_FILE.exists():   # never overwrites your saved rates
    RATES_FILE.write_text(json.dumps(BLANK_RATES, indent=2), encoding="utf-8")

QUOTE_HELP = ("Say the weight and print time for one piece, for example: "
              "'quote 50 grams, 3 hours 30 minutes, quantity 2'.")
NUM = r"(\d+(?:\.\d+)?)"
WORDS = {w: str(i) for i, w in enumerate(
    "one two three four five six seven eight nine ten".split(), 1)}


def load_rates():
    rates = json.loads(RATES_FILE.read_text(encoding="utf-8-sig"))
    bad = [k for k in BLANK_RATES
           if not isinstance(rates.get(k), (int, float)) or rates[k] < 0]
    return rates, bad


def quote(request: str) -> str:
    text = request.lower()
    text = re.sub(rf"\b({'|'.join(WORDS)})\b", lambda m: WORDS[m.group(1)], text)
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)

    def take(pattern):
        nonlocal text
        found = re.findall(pattern, text)
        text = re.sub(pattern, " ", text)
        return found

    qty = take(r"\b(?:quantity|qty)(?: of)? (\d+)\b") + take(r"\b(\d+) (?:pieces?|pcs|copies)\b")
    grams = take(rf"{NUM}\s*(?:grams?|g)\b")
    hours = take(rf"{NUM}\s*(?:hours?|hrs?)\b")
    minutes = take(rf"{NUM}\s*(?:minutes?|mins?)\b")
    # Any number left over, or a repeated value, means something wasn't understood.
    if (re.search(r"\d|\bhalf\b", text) or len(grams) != 1 or len(qty) > 1
            or len(hours) > 1 or len(minutes) > 1 or not (hours or minutes)):
        return "I didn't calculate it. " + QUOTE_HELP

    weight = float(grams[0])
    time_h = float(hours[0] if hours else 0) + float(minutes[0] if minutes else 0) / 60
    count = int(qty[0]) if qty else 1
    if weight <= 0 or time_h <= 0 or count <= 0:
        return "Weight, time and quantity must be more than zero."

    rates, bad = load_rates()
    if bad:
        return (f"I can't quote yet. {len(bad)} rates are missing or invalid. "
                "Say 'open my rates', fill them in and save.")

    material = weight / 1000 * rates["filament_php_per_kg"]
    power = rates["printer_average_watts"] / 1000 * time_h * rates["electricity_php_per_kwh"]
    labor = rates["labor_minutes_per_piece"] / 60 * rates["labor_php_per_hour"]
    base = material + power + labor
    cost = base * (1 + rates["failure_buffer_percent"] / 100)
    price = cost * (1 + rates["markup_percent"] / 100)
    each = round(price, 2)

    print(f"--- Quote per piece: {weight:g} g, {time_h:.2f} h ---\n"
          f"Material       PHP {material:,.2f}\n"
          f"Electricity    PHP {power:,.2f}\n"
          f"Labor          PHP {labor:,.2f}\n"
          f"Failure buffer PHP {cost - base:,.2f}\n"
          f"Markup         PHP {price - cost:,.2f}\n"
          f"Price          PHP {each:,.2f}  x {count} = PHP {each * count:,.2f}")
    hrs, mins = divmod(round(time_h * 60), 60)
    return (f"For {weight:g} grams and {hrs} hours {mins} minutes per piece, "
            f"the price is {each:,.2f} pesos each. Total for {count}: {each * count:,.2f} pesos. "
            "Platform fees, packaging and shipping are not included.")


def draft(platform: str, topic: str) -> str:
    from brain import MODEL, llm   # imported here to avoid a circular import

    prompt = (
        f"Write a short {platform or 'social media'} marketing draft for Hobbyist3D Philippines, "
        "a 3D printing business offering printing as a service, functional parts and prototypes.\n"
        f"Topic: {topic}\n"
        "Use only facts given here. Do not invent prices, discounts, delivery times, materials, "
        "guarantees, stock, reviews or customer stories. Use English unless the topic asks for "
        "Taglish or Filipino. End with an invitation to send a message. Return only the draft."
    )
    result = llm.chat(model=MODEL, messages=[{"role": "user", "content": prompt}])
    content = result.message.content.strip()
    if not content:
        return "The model returned nothing, so no draft was saved."
    DRAFTS.mkdir(exist_ok=True)
    path = DRAFTS / f"draft_{datetime.now():%Y%m%d_%H%M%S_%f}.txt"
    path.write_text(content, encoding="utf-8-sig")
    os.startfile(path)
    return "I saved a draft and opened it, Boss. Check it before posting. I haven't posted anything."


def handle(text: str) -> str | None:
    if re.fullmatch(r"(?:open|show)(?: me)? (?:my |the )?(?:business )?rates", text, re.I):
        os.startfile(RATES_FILE)
        return "Opening your rates file."

    match = re.match(r"(?:(?:give me|make|create|compute) )?(?:a )?(?:price )?quote\b(.*)", text, re.I)
    if match:
        return quote(match.group(1))

    match = re.match(r"(?:draft|write|make|create)(?: me)? (?:a |an )?"
                     r"(?:(facebook|instagram|shopee|lazada) )?"
                     r"(?:marketing )?(?:post|caption|ad|product description)\b(.*)", text, re.I)
    if match:
        topic = re.sub(r"^\W*(?:about|for|on)\b", "", match.group(2), flags=re.I).strip(" ,:")
        if not topic:
            return "What should it be about? Say, for example, 'draft a Facebook post about custom enclosures'."
        return draft(match.group(1), topic)
    return None
