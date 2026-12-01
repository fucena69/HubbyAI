"""The list of apps and websites Hubby may open (apps.json)."""
import json
import re
from pathlib import Path, PureWindowsPath

APPS_FILE = Path(__file__).parent / "apps.json"
DEFAULTS = {"notepad": "notepad.exe", "calculator": "calc.exe", "paint": "mspaint.exe"}
# Programs that can run any command or change the system. Not a complete list.
BLOCKED = set("cmd powershell powershell_ise pwsh wt windowsterminal wsl bash git-bash conhost "
              "wscript cscript mshta rundll32 regsvr32 regedit reg msiexec schtasks shutdown "
              "format diskpart taskkill python pythonw py node".split())


def load_apps() -> dict:
    if not APPS_FILE.exists():
        return dict(DEFAULTS)
    return json.loads(APPS_FILE.read_text(encoding="utf-8-sig"))


def save_apps(apps: dict) -> None:
    APPS_FILE.write_text(json.dumps(apps, indent=2), encoding="utf-8")


def clean_name(name: str) -> str:
    return " ".join(name.lower().split())


def add_app(name: str, target: str) -> None:
    """Validate and save. Raises ValueError with a readable message."""
    name, target = clean_name(name), target.strip().strip('"')
    if not re.fullmatch(r"[a-z0-9][a-z0-9 ]{1,29}", name):
        raise ValueError("Use 2 to 30 letters, numbers or spaces for the name.")
    if re.fullmatch(r"https://[^\s/\\@]+\.[^\s/\\@]+(/\S*)?", target):
        pass
    else:
        path = PureWindowsPath(target)
        if not re.match(r"^[A-Za-z]:\\", target) or path.suffix.lower() != ".exe":
            raise ValueError("Enter an https:// website, or the full path of an .exe "
                             "on a local drive, such as D:\\Apps\\Slicer\\slicer.exe")
        if path.stem.lower() in BLOCKED:
            raise ValueError("That program can run commands or change Windows, so it isn't allowed.")
        if not Path(target).is_file():
            raise ValueError("No file was found at that path.")
    apps = load_apps()
    apps[name] = target
    save_apps(apps)


def remove_app(name: str) -> None:
    apps = load_apps()
    apps.pop(name, None)
    save_apps(apps)
