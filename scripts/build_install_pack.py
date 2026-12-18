"""Build the DECSI on-prem install pack: Markdown docs → HTML + PDF, then one zip.

Run in the app image (WeasyPrint is installed there; python-markdown is installed on the fly):

    docker run --rm -u "$(id -u):$(id -g)" -v "$PWD":/app -w /app decsi_loan-web:latest \
      sh -c "pip install -q --target /tmp/md markdown && PYTHONPATH=/tmp/md python scripts/build_install_pack.py"

Writes, in docs/deployment/:
  DEDEBIT_ON_PREM_INSTALLATION.html / .pdf
  DECSI_INFRASTRUCTURE_REQUIREMENTS.html / .pdf
  CBS_CUTOVER_CHECKLIST.html / .pdf
  Dedebit_OnPrem_Install_Pack.zip   (the above + Markdown sources + INSTALL_DECSI.md)
The pack holds documents only: no license key, no secrets. The software itself ships as the
offline release bundle (scripts/build_release_bundle.sh).
"""

import datetime
import re
import subprocess
import zipfile
from pathlib import Path

import markdown
from weasyprint import HTML

ROOT = Path(__file__).resolve().parent.parent
DEP = ROOT / 'docs' / 'deployment'

DOCS = [
    ('DEDEBIT_ON_PREM_INSTALLATION', 'Dedebit (DECSI) — On-Premises Installation'),
    ('DECSI_INFRASTRUCTURE_REQUIREMENTS', 'What DECSI needs to provide'),
    ('CBS_CUTOVER_CHECKLIST', 'Core banking (Temenos) cutover checklist'),
]

CSS = """
@page { size: A4; margin: 18mm 16mm; @bottom-right { content: counter(page) " / " counter(pages);
        font: 9px system-ui, sans-serif; color: #567; } }
body{font-family:Georgia,serif;max-width:820px;margin:40px auto;padding:0 20px;line-height:1.45;color:#14241c;font-size:15px}
@media print{body{margin:0;padding:0;max-width:none;font-size:11px}}
h1,h2,h3{color:#0b5c3b;font-family:system-ui,sans-serif;break-after:avoid}
h2{border-bottom:2px solid #cfe0d6;padding-bottom:4px;margin-top:1.6em}
code,pre{background:#eef5f1;border-radius:6px;font-size:.9em}
code{padding:1px 4px} pre{padding:12px;overflow:auto;white-space:pre-wrap;break-inside:avoid}
pre code{padding:0;background:none}
table{border-collapse:collapse;width:100%;margin:.8em 0;break-inside:auto}
th,td{border:1px solid #cfe0d6;padding:6px 8px;text-align:left;vertical-align:top} th{background:#e7f2ec}
tr{break-inside:avoid}
.meta{background:#0b5c3b;color:#fff;padding:16px 20px;border-radius:12px;margin-bottom:24px}
.meta h1{color:#fff;margin:0 0 6px;font-size:1.4rem}.meta p{margin:0;opacity:.92}
hr{border:0;border-top:1px solid #cfe0d6;margin:1.5em 0}
"""


def version() -> str:
    try:
        return subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, text=True).strip()
    except Exception:
        return (ROOT / 'VERSION').read_text().strip() if (ROOT / 'VERSION').exists() else 'unversioned'


def render(stem: str, title: str, stamp: str) -> str:
    text = (DEP / f'{stem}.md').read_text(encoding='utf-8')
    body = markdown.markdown(text, extensions=['tables', 'fenced_code', 'sane_lists'])
    # Links to other pack documents point at their HTML twin; repo-relative links become plain text.
    body = re.sub(r'href="([A-Z_]+)\.md"', r'href="\1.html"', body)
    body = re.sub(r'<a href="(\.\./)+[^"]*">(.*?)</a>', r'\2', body)
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title} — Seqela</title>'
        f'<style>{CSS}</style></head><body>'
        f'<div class="meta"><h1>{title}</h1><p>Seqela Technologies · {stamp}</p></div>'
        f'{body}</body></html>'
    )


def main():
    ver = version()
    stamp = f'{datetime.date.today():%d %B %Y} · release {ver}'
    files = []
    for stem, title in DOCS:
        html = render(stem, title, stamp)
        (DEP / f'{stem}.html').write_text(html, encoding='utf-8')
        HTML(string=html, base_url=str(DEP)).write_pdf(DEP / f'{stem}.pdf')
        files += [DEP / f'{stem}.pdf', DEP / f'{stem}.html', DEP / f'{stem}.md']
        print(f'built {stem}.html/.pdf')
    files.append(ROOT / 'INSTALL_DECSI.md')
    out = DEP / 'Dedebit_OnPrem_Install_Pack.zip'
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.name)
        z.writestr('README.txt', (
            f'DECSI Loan Hub — on-prem install pack ({stamp})\n\n'
            '1. DECSI_INFRASTRUCTURE_REQUIREMENTS.pdf — prepare these items before installation day.\n'
            '2. DEDEBIT_ON_PREM_INSTALLATION.pdf      — installation guide for DECSI IT.\n'
            '3. CBS_CUTOVER_CHECKLIST.pdf             — core banking (Temenos) connection and sign-off.\n'
            '4. INSTALL_DECSI.md                      — one-page install handout.\n\n'
            'The software is delivered separately as decsi-loan-hub-<version>.tar.gz with a .sha256 file.\n'
            'The license key is inside that bundle (deploy/license/license.key).\n'
        ))
    print(f'wrote {out.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
