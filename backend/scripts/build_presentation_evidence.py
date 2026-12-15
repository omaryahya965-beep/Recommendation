"""Render the presentation seed's evidence PDFs with headless Chrome.

    python scripts/build_presentation_evidence.py [path-to-chrome]

Writes apps/accounts/demo_assets/<name>.pdf from the definitions in
apps/accounts/presentation_evidence.py. Chrome does the Arabic shaping, so
no PDF library is needed. Only needed when those definitions change; the
PDFs are kept next to the seed command.
"""
from __future__ import annotations

import html
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from apps.accounts.presentation_evidence import DOCUMENTS  # noqa: E402

OUT = BACKEND / "apps" / "accounts" / "demo_assets"
CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "google-chrome",
    "chromium",
]

PAGE = """<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><style>
@page {{ size: A4; margin: 22mm 20mm; }}
body {{ font-family: "Segoe UI", Tahoma, Arial, sans-serif; color: #1f2933; font-size: 13pt; line-height: 1.9; }}
header {{ display: flex; justify-content: space-between; border-bottom: 2px solid #0f5132; padding-bottom: 8px; }}
header .org {{ font-weight: 700; color: #0f5132; font-size: 15pt; }}
header .meta {{ text-align: left; font-size: 11pt; color: #52606d; }}
h1 {{ font-size: 17pt; margin: 26px 0 14px; color: #102a43; }}
table {{ width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 12pt; }}
th, td {{ border: 1px solid #bcccdc; padding: 6px 10px; text-align: right; }}
th {{ background: #e6f2ec; }}
.sign {{ margin-top: 48px; display: flex; justify-content: space-between; font-size: 12pt; }}
footer {{ position: fixed; bottom: 0; width: 100%; text-align: center; font-size: 9pt; color: #829ab1; }}
</style></head><body>
<header><div><div class="org">بلدية البيرة</div><div>{department}</div></div>
<div class="meta">الرقم: <bdi dir="ltr">{ref}</bdi><br>التاريخ: <bdi dir="ltr">{date}</bdi></div></header>
<h1>{title}</h1>
{body}
<div class="sign"><div>المعدّ: ..................</div><div>المعتمد: ..................</div></div>
<footer>مستند توضيحي أُعدّ لأغراض العرض التجريبي لنظام رقيب</footer>
</body></html>"""


def render(department, ref, date, title, paragraphs, table):
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    if table:
        head, *rows = table
        body += "<table><tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in head) + "</tr>"
        for row in rows:
            body += "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>"
        body += "</table>"
    return PAGE.format(
        department=html.escape(department), ref=html.escape(ref), date=html.escape(date),
        title=html.escape(title), body=body,
    )


def find_chrome(explicit=None):
    for candidate in ([explicit] if explicit else []) + CHROME_CANDIDATES:
        if candidate and (Path(candidate).exists() or shutil.which(candidate)):
            return candidate
    raise SystemExit("Chrome not found; pass its path as the first argument.")


def main():
    chrome = find_chrome(sys.argv[1] if len(sys.argv) > 1 else None)
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for name, spec in DOCUMENTS.items():
            page = Path(tmp) / (Path(name).stem + ".html")
            page.write_text(render(*spec), encoding="utf-8")
            target = OUT / name
            subprocess.run(
                [chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                 f"--user-data-dir={Path(tmp) / 'profile'}",
                 f"--print-to-pdf={target}", page.as_uri()],
                check=True, capture_output=True, timeout=120,
            )
            print(f"{target.name}: {target.stat().st_size} bytes")


if __name__ == "__main__":
    main()
