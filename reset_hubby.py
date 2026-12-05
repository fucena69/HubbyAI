"""Reset Hubby: delete what he has learned and saved, so he starts fresh.

Close Hubby first (the brain window and the voice window), then run:
    python reset_hubby.py              pick what to erase, one question at a time
    python reset_hubby.py --dry-run    only show what would be erased
    python reset_hubby.py --all        erase everything below (still asks you to type RESET)
    python reset_hubby.py --all --yes  erase everything without asking (for scripts)

Never touched: your code, the downloaded voices and AI models (voices\\, models\\, cache\\whisper,
Ollama, Hunyuan), and the files YOU put in the knowledge folder. Only the search index of them is erased.
"""
import json
import shutil
import socket
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

BASE = Path(__file__).parent
DB = BASE / "jarvis.db"

# name -> (what it is, files/folders to delete, database tables to empty)
GROUPS = {
    "memory": ("Memories, saved conversations and chat history",
               [], {"jarvis.db": ["facts", "messages", "chatlog", "settings"]}),
    "reminders": ("Reminders, alarms and the list of calendar events Hubby added",
                  [], {"jarvis.db": ["reminders", "alarms", "gcal_events"]}),
    "models": ("Generated 3D models (STL files) and their history", ["generated_models"], {}),
    "face": ("Face recognition data and saved face photos", ["face_data.json", "face_samples"], {}),
    "voice": ("Voice recognition data", ["voice_data.json"], {}),
    "knowledge": ("The knowledge index (your files in the knowledge folder are NOT deleted)", ["knowledge.db"], {}),
    "cache": ("Temporary files, drafts and Python caches", ["temp", "drafts", "__pycache__", "skills/__pycache__"], {}),
    "settings": ("Settings: voice choice, apps list, business rates, email settings, learned skills",
                 ["voice_settings.json", "apps.json", "business_rates.json", "capabilities.json",
                  "pending_updates.json", "email_data.json", "h3d_data.json"], {}),
    "secrets": ("API keys (secrets.json) and saved Gmail / Google sign-ins in Windows Credential Manager",
                ["secrets.json", "google_client.json"], {}),
}
KEYRING_SERVICES = {"hubby-gmail": "email_data.json", "hubby-gcal": None, "hubby-h3d": None}


def size_of(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def table_count(table: str):
    try:
        with closing(sqlite3.connect(DB)) as con:
            return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.Error:
        return None


def describe(group: str) -> list[str]:
    _, paths, tables = GROUPS[group]
    lines = []
    for rel in paths:
        path = BASE / rel
        if path.exists():
            lines.append(f"{rel} ({human(size_of(path))})")
    for _, names in tables.items():
        for table in names:
            count = table_count(table)
            if count:
                lines.append(f"{count} rows in {table}")
    if group == "secrets":
        lines += [f"saved sign-in: {service}" for service in KEYRING_SERVICES if _keyring_accounts(service)]
    return lines


def brain_is_running() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", 8000)) == 0


def _keyring_accounts(service: str) -> list[str]:
    try:
        import keyring
    except ImportError:
        return []
    accounts = []
    if service == "hubby-gmail":
        try:
            address = json.loads((BASE / "email_data.json").read_text(encoding="utf-8")).get("address")
        except (OSError, ValueError):
            address = None
        if address and keyring.get_password(service, address):
            accounts.append(address)
    else:
        account = "token" if service == "hubby-h3d" else "refresh-token"
        if keyring.get_password(service, account):
            accounts.append(account)
    return accounts


def erase(group: str) -> list[str]:
    done = []
    _, paths, tables = GROUPS[group]
    for rel in paths:
        path = BASE / rel
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
            done.append(rel + "/")
        elif path.exists():
            path.unlink()
            done.append(rel)
    for _, names in tables.items():
        if DB.exists():
            with closing(sqlite3.connect(DB)) as con, con:
                for table in names:
                    try:
                        con.execute(f'DELETE FROM "{table}"')
                        done.append(f"table {table}")
                    except sqlite3.Error:
                        pass          # that table was never created
            with closing(sqlite3.connect(DB)) as con:
                con.execute("VACUUM")
    if group == "secrets":
        try:
            import keyring
            for service in KEYRING_SERVICES:
                for account in _keyring_accounts(service):
                    keyring.delete_password(service, account)
                    done.append(f"sign-in {service}")
        except ImportError:
            pass
    return done


def ask(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def main() -> int:
    args = set(sys.argv[1:])
    dry, everything, assume_yes = "--dry-run" in args, "--all" in args, "--yes" in args
    if brain_is_running() and not dry:
        print("Hubby's brain is still running (port 8000). Close the brain and voice windows first, then run this again.")
        return 1

    found = {g: describe(g) for g in GROUPS}
    print("\nWhat Hubby has saved:\n")
    for group, (label, _, _) in GROUPS.items():
        state = ", ".join(found[group]) if found[group] else "nothing"
        print(f"  {group:10} {label}\n             -> {state}")
    if dry:
        print("\nDry run only. Nothing was erased.")
        return 0

    chosen = [g for g in GROUPS if found[g]] if everything else \
        [g for g in GROUPS if found[g] and ask(f"\nErase '{g}'?  ({GROUPS[g][0]})")]
    if not chosen:
        print("\nNothing selected. Nothing was erased.")
        return 0
    print("\nWill erase:", ", ".join(chosen))
    if not (assume_yes and everything) and input("Type RESET to confirm: ").strip() != "RESET":
        print("Cancelled. Nothing was erased.")
        return 0
    for group in chosen:
        for item in erase(group):
            print("  erased", item)
    print("\nDone. Start Hubby again; he will begin fresh.")
    if "secrets" in chosen:
        print("You will need to enter your API keys and email password again in the control panel.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
