"""Render the second-edition manuscript. Requires markdown-it-py and Playwright Chromium."""

from base64 import b64encode
from pathlib import Path
import re
from urllib.parse import urljoin

from markdown_it import MarkdownIt
from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
PAPER = ROOT / "paper"
# Resolve local paper and study links against the frozen experiment, never moving main.
BASE = "https://github.com/FOUNDUPS/fractal-mall/blob/b8b4d30e1e0487776daf2c1371af0f340a4077e2/paper/"
STYLE = """
@page { size: A4; margin: 0 }
* { box-sizing: border-box }
body { margin: 0; color: #1b303e }
section { width: 210mm; height: 297mm; padding: 14mm 19mm 13mm; display: flex;
          flex-direction: column; break-after: page }
section:last-child { break-after: auto }
header, footer { display: flex; align-items: center; justify-content: space-between;
                 color: #235d5f; font: bold 9pt/1.2 Arial, sans-serif; letter-spacing: .05em }
header { border-bottom: 1px solid #9ebcb8; padding-bottom: 3mm }
footer { border-top: 1px solid #9ebcb8; padding-top: 3mm; margin-top: auto }
main { padding: 6mm 0; font: 13pt/1.43 Cambria, Georgia, serif }
h1, h2, h3 { color: #123f44; line-height: 1.1; margin: 0 0 4mm; text-wrap: balance }
h1 { font-size: 2.52em }
h2 { font-size: 2em }
h3 { font-size: 1.27em; margin: 5mm 0 2mm }
a { color: #005d86; text-decoration-thickness: .55pt; text-underline-offset: 1.6pt }
p { margin: 0 0 3.8mm }
p:last-child { margin: 0 }
li { margin-bottom: 2mm }
ol { padding-left: 1.5em }
table { width: 100%; border-collapse: collapse; margin: 4mm 0 5mm; text-align: left;
        font: .85em/1.35 Arial, sans-serif }
td, th { padding: 2.3mm 3mm; border-bottom: .5pt solid #c0d3d1; vertical-align: top }
th { background: #154d50; color: white }
td:first-child { width: 39% }
tr:nth-child(even) { background: #eff6f5 }
img { display: block; margin: auto; width: 100%; max-height: 76mm; object-fit: contain }
section:first-child p:first-of-type, p:has(>em:only-child) {
  font: .82em/1.38 Arial, sans-serif; color: #3b6066 }
"""


def main():
    source = (PAPER / "edition-2.md").read_text(encoding="utf-8")
    parts = re.split(r"(?=^## )", source, flags=re.MULTILINE)
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    sheets = []
    for number, part in enumerate(parts, 1):
        body = md.render(part)
        sheets.append(
            "<section><header><span>FOUNDUPS &nbsp; / &nbsp; RESEARCH NOTEBOOK</span>"
            "<span>03 DEC 2026</span></header><main>" + body + "</main>"
            "<footer><span>FRACTAL MALL &nbsp; / &nbsp; REVIEW DRAFT 02</span>"
            f"<span>{number:02} &nbsp; / &nbsp; {len(parts):02}</span></footer></section>"
        )
    html = ('<!doctype html><meta charset="utf-8"><title>From a Mall tile to its source and back</title>'
            f'<style>{STYLE}</style>' + "".join(sheets))
    figure = b64encode((PAPER / "figures/shared-player.jpg").read_bytes()).decode("ascii")
    html = html.replace('src="figures/shared-player.jpg"', f'src="data:image/jpeg;base64,{figure}"')
    with sync_playwright() as p, p.chromium.launch() as browser:
        page = browser.new_page(offline=True)
        page.set_content(html)
        page.emulate_media(media="print")
        links = page.locator("a").all()
        for link in links:
            link.evaluate("(a, url) => a.href = url", urljoin(BASE, link.get_attribute("href")))
        page.evaluate("""async () => {
          await document.fonts.ready;
          await Promise.all([...document.images].map(image => image.decode()));
          for (const sheet of document.querySelectorAll('section')) {
            const main = sheet.querySelector('main');
            const fits = () => sheet.scrollHeight <= sheet.clientHeight + 1 &&
              sheet.scrollWidth <= sheet.clientWidth + 1 &&
              sheet.querySelector('footer').getBoundingClientRect().bottom <=
                sheet.getBoundingClientRect().bottom - 47;
            let size = 13.5;
            main.style.fontSize = size + 'pt';
            while (!fits() && size > 11) main.style.fontSize = (size -= 0.125) + 'pt';
            if (!fits()) throw Error('Text exceeds the page in ' + main.innerText.slice(0, 50));
          }
        }""")
        page.pdf(path=str(PAPER / "edition-2.pdf"), prefer_css_page_size=True,
                 print_background=True, tagged=True, outline=True)
        print(len(sheets), "sheets,", len(links), "source links")


if __name__ == "__main__":
    main()
