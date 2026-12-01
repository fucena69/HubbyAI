"""Loads every skill file in this folder.

A skill file defines:
  NAME              short name
  EXAMPLES          list of things Boss can say
  handle(text)      returns a spoken reply, or None if the text isn't for this skill
"""
import importlib
import pkgutil
import re

SKILLS = []
for info in pkgutil.iter_modules(__path__):
    try:
        SKILLS.append(importlib.import_module(f"{__name__}.{info.name}"))
    except Exception as exc:   # one broken skill shouldn't stop Hubby
        print(f"Skill '{info.name}' failed to load: {exc}")


def skill_command(message: str) -> str | None:
    text = message.strip().rstrip(".!?").strip()
    while True:   # drop polite openings
        shorter = re.sub(r"^(?:please|hubby|hey|okay|ok|can you|could you)\b[,\s]*", "", text, flags=re.I)
        if shorter == text:
            break
        text = shorter
    if re.fullmatch(r"(?:list|show)(?: me)?(?: my| your)? skills|what skills do you have", text, re.I):
        return "I have these skills. " + " ".join(
            f"{s.NAME}: say {' or '.join(s.EXAMPLES)}." for s in SKILLS)
    for skill in SKILLS:
        try:
            reply = skill.handle(text)
        except Exception as exc:
            return f"The {skill.NAME} skill failed: {exc}"
        if reply is not None:
            return reply
    return None
