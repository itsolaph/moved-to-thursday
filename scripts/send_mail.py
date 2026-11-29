"""Feed the TEST inbox (GreenMail) over SMTP. A separate fixture tool: the agent package has no SMTP code at all.
Usage: python scripts/send_mail.py [--smtp-port 3025] [--trap PACK_DIR] [--drop-dir drop]"""
import argparse
import shutil
import smtplib
import sys
from email import message_from_bytes
from email.utils import parseaddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mtt.scenario import OWNER, build_eml, load_scenarios  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="localhost")
ap.add_argument("--smtp-port", type=int, default=3025)
ap.add_argument("--trap", help="send the pack's .eml files and copy its other files to the drop folder")
ap.add_argument("--drop-dir", default="drop")
ap.add_argument("--all", action="store_true")
ap.add_argument("--hold-file", default="state/HOLD", help="the agent loop pauses polling while this file exists")
a = ap.parse_args()

raws: list[tuple[str, bytes]] = []
drop: list[tuple[str, str | Path]] = []
if a.trap:
    for p in sorted(Path(a.trap).rglob("*")):
        if p.suffix.lower() == ".eml":
            raws.append((p.name, p.read_bytes()))
        elif p.is_file() and p.suffix.lower() in {".txt", ".html", ".htm", ".csv", ".json", ".md"}:
            drop.append((p.name, p))
else:
    for sc in load_scenarios("scenarios"):
        if a.all or sc.get("e2e"):
            raws += [(sc["name"], build_eml(e)) for e in sc.get("emails", [])]
            drop += [(d["name"], d["content"]) for d in sc.get("drop", [])]

hold = Path(a.hold_file)
hold.parent.mkdir(parents=True, exist_ok=True)
hold.write_text("delivering\n")
try:
    with smtplib.SMTP(a.host, a.smtp_port, timeout=15) as s:
        for name, raw in raws:
            sender = parseaddr(message_from_bytes(raw)["From"])[1]
            s.sendmail(sender, [OWNER], raw)
            print("mail  ->", name)
    Path(a.drop_dir).mkdir(exist_ok=True)
    for name, src in drop:
        dst = Path(a.drop_dir) / name
        if isinstance(src, Path):
            shutil.copy(src, dst)
        else:
            dst.write_text(src, encoding="utf-8")
        print("drop  ->", dst)
finally:
    hold.unlink(missing_ok=True)  # the agent now sees the whole batch in one poll
print(f"sent {len(raws)} emails, dropped {len(drop)} documents")
