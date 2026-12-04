"""Show 3D models Hubby made earlier."""
import re

import modelstore

NAME = "Model history"
EXAMPLES = ["show my previous model", "show my last 3D models", "show model number 3",
            "show the table model", "how many models have I made"]

WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}
SHOW = r"(?:show|display|bring up|pull up|open|load|switch to|go back to|view|see|get)"
FILLER = set("show display bring pull up open load switch to go back view see get me the my a an of "
             "please 3d model models previous last earlier older prior next newer latest newest number one "
             "that i made created generated again with for".split())


def _number(value: str) -> int | None:
    value = value.lower()
    return int(value) if value.isdigit() else WORDS.get(value)


def _show(model: dict, models: list[dict]) -> str:
    modelstore.show(model["id"])
    position = next(i for i, m in enumerate(models, 1) if m["id"] == model["id"])
    return (f"Showing {modelstore.describe(model)}. It is number {position} of {len(models)}, "
            "counting from the newest.")


def _list(models: list[dict]) -> str:
    if not models:
        return "You haven't made any 3D models yet, Boss."
    top = " ".join(f"{i}: {m['name']}." for i, m in enumerate(models[:5], 1))
    more = f" And {len(models) - 5} older ones." if len(models) > 5 else ""
    return (f"You have {len(models)} saved 3D models. Newest first. {top}{more} "
            "They are also listed on the dashboard. Say show model number and a number.")


def handle(text: str) -> str | None:
    t = text.strip().rstrip(".!?").strip().lower()
    if not re.search(r"\bmodels?\b", t) or re.search(r"\b(?:images?|pictures?|photos?|face)\b", t):
        return None
    if re.search(r"\b(?:create|make|generate|build|download|save|bambu|delete|remove)\b", t):
        return None

    models = modelstore.all_models()          # newest first
    if re.fullmatch(r"how many (?:3d )?models.*", t):
        return f"You have {len(models)} saved 3D models, Boss."
    if re.fullmatch(r"(?:list|show|what|which)(?: me)?(?: all)?(?: of)?(?: my| the)?(?: 3d)? models?"
                    r"(?: history| list)?(?: (?:have )?i (?:have )?(?:made|created|generated))?"
                    r"|what (?:3d )?models (?:have|did) i (?:made|create|created|generate|generated|make)", t):
        return _list(models)

    if not models:
        return "You haven't made any 3D models yet, Boss."
    m = re.search(r"\b(?:last|latest|recent|newest)\s+(\d+|" + "|".join(WORDS) + r")\s+(?:3d\s+)?models?\b", t)
    if m and (n := _number(m.group(1))):
        shown = models[:n]
        return f"Your last {len(shown)} models, newest first. " + " ".join(
            f"{i}: {x['name']}." for i, x in enumerate(shown, 1)) + " They are also on the dashboard."
    current = modelstore.current()
    index = next((i for i, m in enumerate(models) if current and m["id"] == current["id"]), 0)

    if re.search(r"\b(?:previous|earlier|older|prior|one before|go back)\b", t):
        if index + 1 >= len(models):
            return "That is the oldest model I have, Boss."
        return _show(models[index + 1], models)
    if re.search(r"\b(?:next|newer|one after)\b", t):
        if index == 0:
            return "That is already the newest model, Boss."
        return _show(models[index - 1], models)
    if re.search(rf"\b{SHOW}\b.*\b(?:last|latest|newest|most recent)\b", t) and not re.search(r"\d|\b(?:" + "|".join(WORDS) + r")\b", t):
        return _show(models[0], models)

    m = re.search(r"\b(?:number|no\.?|#)\s*(\d+|" + "|".join(WORDS) + r")\b", t) or \
        re.search(r"\b(\d+)(?:st|nd|rd|th)\b", t) or re.search(r"\bthe (" + "|".join(WORDS) + r") model\b", t)
    if m:
        n = _number(m.group(1))
        if not n or n > len(models):
            return f"I only have {len(models)} saved models, Boss."
        return _show(models[n - 1], models)

    if re.match(SHOW + r"\b", t):
        keys = [w for w in re.findall(r"[a-z0-9]+", t) if w not in FILLER]
        if not keys:
            return None
        found = [m for m in models if all(k in re.findall(r"[a-z0-9]+", m["name"].lower()) or k in m["name"].lower()
                                          for k in keys)]
        if not found:
            return f"I couldn't find a saved model matching {' '.join(keys)}. Say list my models to hear them."
        reply = _show(found[0], models)
        if len(found) > 1:
            reply += f" {len(found)} models matched, so I picked the newest."
        return reply
    return None
