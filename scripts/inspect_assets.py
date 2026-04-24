from __future__ import annotations

import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import zipfile

from openpyxl import load_workbook


def preview_xlsx(path: Path) -> None:
    workbook = load_workbook(path, read_only=True, data_only=True)
    print("XLSX_SHEETS")
    for sheet in workbook.worksheets:
        rows = list(sheet.iter_rows(min_row=1, max_row=3, values_only=True))
        print(f"SHEET: {sheet.title}")
        print(json.dumps(rows, ensure_ascii=False))


def preview_docx(path: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    tree = ET.fromstring(xml)
    texts = [node.text for node in tree.iterfind(".//w:t", ns) if node.text]
    merged = "".join(texts)
    print(f"DOCX: {path.name}")
    print(merged[:2000].replace("\n", " "))
    print("---")


def main() -> None:
    root = Path(sys.argv[1])
    preview_xlsx(root / "育商大模型外呼评测.xlsx")
    print("DOCX_PREVIEWS")
    for name in [
        "育商外呼评测标准V2.0.docx",
        "育商文触、外呼评测体系方案.docx",
        "大模型外呼2.0.docx",
        "AI大模型外呼-双日会0414.docx",
        "迭代问题进展 (1).docx",
    ]:
        preview_docx(root / name)


if __name__ == "__main__":
    main()
