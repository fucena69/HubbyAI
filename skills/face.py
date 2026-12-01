"""Ask Hubby whether he can see you."""
import re

NAME = "Face check"
EXAMPLES = ["who am I", "can you see me"]


def handle(text: str) -> str | None:
    if re.fullmatch(r"who am i|(?:(?:can|do) you )?(?:see|recognize|recognise) me", text, re.I):
        import faceid
        return faceid.describe()
    return None
