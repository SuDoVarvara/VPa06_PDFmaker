#!/usr/bin/env python3
"""Выбор одного чека из CSV/JSON и экспорт в PDF через WeasyPrint.

Установка: python -m pip install weasyprint
Запуск:    python generate_pdf.py

Рядом со скриптом расположите data/ и templates/; output/ создаётся
автоматически. Шаблон использует плейсхолдеры {{ invoice_id }}, {{ name }}
и другие имена полей выбранной записи.
"""
from __future__ import annotations

import csv
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
TEMPLATES_DIR = ROOT / "templates"
OUTPUT_DIR = ROOT / "output"
PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


def find_files(directory: Path, extensions: set[str]) -> list[Path]:
    """Найти подходящие файлы, включая вложенные каталоги."""
    if not directory.is_dir():
        raise ValueError(f"Создайте папку: {directory}")
    files = sorted(
        (p for p in directory.rglob("*")
         if p.is_file() and p.suffix.lower() in extensions),
        key=lambda p: p.relative_to(directory).as_posix().casefold(),
    )
    if not files:
        raise ValueError(f"Нет подходящих файлов в {directory}")
    return files


def menu(title: str, entries: list[str]) -> None:
    print(f"\n{title}\n" + "─" * 48)
    for index, entry in enumerate(entries, 1):
        print(f"  {index:>3}. {entry}")
    print("    0. Выход")


def choose(prompt: str, count: int) -> int:
    """Вернуть индекс выбранного варианта, проверяя ввод."""
    while True:
        answer = input(f"{prompt} [1–{count}, 0 — выход]: ").strip()
        if answer == "0":
            raise KeyboardInterrupt
        if answer.isdecimal() and 1 <= int(answer) <= count:
            return int(answer) - 1
        print("Введите номер варианта из списка.")


def load_records(path: Path) -> list[dict]:
    """CSV с запятой, точкой с запятой или табуляцией; JSON — список записей."""
    if path.suffix.lower() == ".csv":
        try:
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            content = path.read_text(encoding="cp1251")
        try:
            dialect = csv.Sniffer().sniff(content[:8192], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(content.splitlines(keepends=True), dialect=dialect)
        if not reader.fieldnames:
            raise ValueError("В CSV отсутствуют заголовки столбцов.")
        headers = [header.strip() for header in reader.fieldnames]
        if not all(headers) or len(set(headers)) != len(headers):
            raise ValueError("Заголовки CSV должны быть непустыми и уникальными.")
        reader.fieldnames = headers
        records = list(reader)
        if any(None in row or None in row.values() for row in records):
            raise ValueError("В CSV есть строки с неверным числом столбцов.")
    else:
        records = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(records, dict):
            records = next(
                (records[key] for key in ("invoices", "rows", "data")
                 if isinstance(records.get(key), list)),
                [records],
            )
    if not isinstance(records, list) or not records or not all(
        isinstance(row, dict) for row in records
    ):
        raise ValueError("Ожидается непустой список записей.")

    normalized = {}
    for index, row in enumerate(records, 1):
        keys = [key for key in row
                if re.sub(r"[\s_-]+", "", key).casefold() == "invoiceid"]
        if len(keys) != 1 or not isinstance(row[keys[0]], (str, int, float)) or isinstance(row[keys[0]], bool):
            raise ValueError(f"Запись №{index}: отсутствует корректный invoice_id.")
        invoice_id = str(row[keys[0]]).strip()
        if not invoice_id:
            raise ValueError(f"Запись №{index}: пустой invoice_id.")
        if invoice_id in normalized:
            raise ValueError(f"Повторяющийся ID {invoice_id}. Нужна одна запись на чек.")
        normalized[invoice_id] = {**row, "invoice_id": invoice_id}
    return list(normalized.values())


def fill_template(template: str, record: dict) -> str:
    """Безопасно подставить значения в HTML (не исполнять код из данных)."""
    def substitute(match: re.Match) -> str:
        field = match.group(1).strip()
        if field not in record:
            raise ValueError(f"Поле «{field}» отсутствует в выбранном чеке.")
        value = record[field]
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        return html.escape("" if value is None else str(value), quote=True)
    return PLACEHOLDER.sub(substitute, template)


def print_css() -> str:
    # Необязательные локальные файлы шрифтов в папке fonts/.
    font_rules = []
    for filename, family, weight in (
        ("Roboto-Regular.ttf", "Roboto", 400),
        ("Roboto-Bold.ttf", "Roboto", 700),
        ("DejaVuSans.ttf", "DejaVu Sans", 400),
        ("DejaVuSans-Bold.ttf", "DejaVu Sans", 700),
    ):
        path = ROOT / "fonts" / filename
        if path.is_file():
            font_rules.append(
                f'@font-face {{ font-family: "{family}"; src: url("{path.as_uri()}"); font-weight: {weight}; }}'
            )
    return "\n".join(font_rules) + """
        @page { size: A4; margin: 15mm; }
        html, body, table, th, td {
            font-family: Roboto, "DejaVu Sans", Arial, sans-serif !important;
        }
        table { width: 100%; border-collapse: collapse; table-layout: fixed; }
        th, td {
            border: 1px solid #aaa; padding: 6px;
            text-align: center; overflow-wrap: break-word; white-space: normal;
        }
        thead { display: table-header-group; }
        img { max-width: 100%; }
    """


def create_pdf(record: dict, template: Path) -> Path:
    from weasyprint import CSS, HTML
    from weasyprint.text.fonts import FontConfiguration

    content = fill_template(template.read_text(encoding="utf-8-sig"), record)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^\w.-]+", "_", record["invoice_id"]).strip("._")[:90] or "receipt"
    destination = OUTPUT_DIR / f"invoice_{safe_id}.pdf"
    index = 2
    while destination.exists():
        destination = OUTPUT_DIR / f"invoice_{safe_id}_{index}.pdf"
        index += 1

    fonts = FontConfiguration()
    stylesheet = CSS(string=print_css(), font_config=fonts)
    pdf = HTML(string=content, base_url=str(template.parent)).write_pdf(
        stylesheets=[stylesheet], font_config=fonts
    )
    destination.write_bytes(pdf)
    return destination


def open_pdf(path: Path) -> None:
    """Открыть PDF в системном просмотрщике."""
    if sys.platform == "win32":
        os.startfile(str(path.resolve()))
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path.resolve())], check=True)
    else:
        subprocess.run(["xdg-open", str(path.resolve())], check=True)


def main() -> int:
    print("═" * 48)
    print("              ГЕНЕРАТОР ЧЕКОВ PDF")
    print("═" * 48)
    try:
        files = find_files(DATA_DIR, {".csv", ".json"})
        templates = find_files(TEMPLATES_DIR, {".html", ".htm"})
        menu("Файлы данных", [str(p.relative_to(DATA_DIR)) for p in files])
        menu("HTML-шаблоны", [str(p.relative_to(TEMPLATES_DIR)) for p in templates])
        data = files[choose("Выберите файл данных", len(files))]
        template = templates[choose("Выберите шаблон", len(templates))]
        records = load_records(data)
        menu("Доступные чеки (invoice ID)", [row["invoice_id"] for row in records])
        record = records[choose("Выберите чек", len(records))]
        destination = create_pdf(record, template)
        print(f"\n✓ PDF сохранён: {destination}")
        try:
            open_pdf(destination)
        except (OSError, subprocess.CalledProcessError) as error:
            print(f"Не удалось открыть PDF автоматически: {error}")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\nРабота завершена.")
        return 0
    except ImportError:
        print("\nУстановите WeasyPrint: python -m pip install weasyprint", file=sys.stderr)
        return 1
    except (OSError, ValueError, csv.Error) as error:
        print(f"\nОшибка: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
