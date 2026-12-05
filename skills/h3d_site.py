"""New quotations and messages from the Hobbyist3D website."""
import re

import h3dsite

NAME = "Website"
EXAMPLES = ["check my website", "any new quotations", "read my website messages",
            "read quotation number one", "turn off website alerts"]

NUMBERS = {"one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3, "four": 4, "fourth": 4,
           "five": 5, "fifth": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
KINDS = r"(quotations?|quotes?|messages?|inquiries|enquiries|orders|notifications?)"
OPENER = r"(?:(?:check|read|show|list|what(?:'s| is| are)|any|do i have(?: any)?|are there(?: any)?)(?: me)?)"
SITE = r"(?:(?: on| from| in| at)?(?: my| the)?(?: hobbyist ?3d)? (?:website|web site|site))"


def to_types(word: str | None) -> tuple[str, ...]:
    word = (word or "").lower()
    if word.startswith(("quot", "inq", "enq", "order")):
        return ("quotation",)
    if word.startswith("mess"):
        return ("message",)
    return ("quotation", "message")


def handle(text: str) -> str | None:
    t = text.strip().rstrip(".!?").strip().lower()

    m = re.fullmatch(r"turn (on|off) (?:my )?(?:website|site|quotation|quote|message)(?: and (?:message|quotation)s?)? "
                     r"(?:alerts|notifications|updates)", t)
    if m:
        if not h3dsite.configured():
            return "Your website isn't connected yet. Run python h3dsite.py setup in my folder."
        h3dsite.set_notify(m.group(1) == "on")
        return "Website alerts are on." if m.group(1) == "on" else "Website alerts are off."

    m = re.fullmatch(rf"read(?: me)?(?: the)?(?: website)? {KINDS} (?:number )?(\w+)", t) or \
        re.fullmatch(rf"read(?: me)?(?: the)? (first|second|third|fourth|fifth) (?:website )?{KINDS}", t)
    if m:
        groups = m.groups()
        word, number_word = (groups[0], groups[1]) if groups[1] in NUMBERS or groups[1].isdigit() else (groups[1], groups[0])
        number = int(number_word) if number_word.isdigit() else NUMBERS.get(number_word)
        if not number:
            return None            # "read email number..." and others belong to other skills
        wanted = None if to_types(word) == ("quotation", "message") else to_types(word)[0]
        if not h3dsite.configured():
            return "Your website isn't connected yet. Run python h3dsite.py setup in my folder."
        return h3dsite.detail(number, wanted)

    m = (re.fullmatch(rf"{OPENER}(?: new| latest| recent| unread)* ?(?:website |site )?{KINDS}(?:{SITE})?", t)
         or re.fullmatch(rf"{OPENER}(?: my)?(?: new| latest| recent)* (?:website|web site|site)(?: {KINDS})?", t)
         or re.fullmatch(r"what(?:'s| is) new(?:" + SITE + r")?", t) and re.search(r"site", t))
    if m:
        if not h3dsite.configured():
            return "Your website isn't connected yet. Run python h3dsite.py setup in my folder."
        word = m.group(1) if m.lastindex else None
        types = to_types(word)
        try:
            items = h3dsite.latest(types)
        except h3dsite.SiteError as exc:
            return str(exc)
        label = "items" if len(types) > 1 else ("quotations" if types[0] == "quotation" else "messages")
        return h3dsite.list_reply(items, label)
    return None
