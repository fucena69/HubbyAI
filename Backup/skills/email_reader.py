"""Open Gmail and read website emails (read-only)."""
import os
import re

NAME = "Email"
EXAMPLES = ["open my email", "check my email", "read email number one"]
NUMBERS = {"one": 1, "first": 1, "two": 2, "to": 2, "second": 2, "three": 3, "third": 3,
           "four": 4, "for": 4, "fourth": 4, "five": 5, "fifth": 5,
           "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
MAIL = r"(?:e[ -]?mails?|gmail|mail|inbox)"


def handle(text: str) -> str | None:
    if re.fullmatch(rf"open (?:my |the )?{MAIL}", text, re.I):
        os.startfile("https://mail.google.com/")
        return "Opening Gmail, Boss."

    m = (re.fullmatch(rf"(?:read|open) (?:me )?(?:the )?{MAIL} (?:number )?(\w+)", text, re.I)
         or re.fullmatch(r"(?:read|open) (?:me )?number (\w+)", text, re.I)
         or re.fullmatch(rf"(?:read|open) (?:me )?the (first|second|third|fourth|fifth) (?:one|{MAIL})",
                         text, re.I))
    if m:
        word = m.group(1).lower()
        number = int(word) if word.isdigit() else NUMBERS.get(word)
        if not number:   # never pass an email request to the AI model
            return "Say check my email, then read email number one."
        import mailbox_reader
        return mailbox_reader.read(number)

    if re.fullmatch(rf"read (?:me )?(?:my |the )?(?:latest|newest|last) (?:website )?{MAIL}", text, re.I):
        import mailbox_reader
        return mailbox_reader.read(0)

    if re.fullmatch(rf"(?:(?:check|read)(?: me)?(?: my| the)?|(?:do i have|are there|is there)"
                    rf"(?: any| an| a)?|any)(?: new| website| unread)* {MAIL}"
                    rf"(?: (?:from|about) .+)?", text, re.I):
        import mailbox_reader
        return mailbox_reader.summary()
    return None
