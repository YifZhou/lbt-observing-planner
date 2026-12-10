#!/usr/bin/env python3
"""
Local server for the LBT observing planner.

Usage:
  python3 lbt_observer_app/server.py --run 2026b-run01 --port 8765

The server uses only the Python standard library. It serves the static UI and
loads each run's scraper files, readmes, and observer state.
"""

from __future__ import annotations

import argparse
import csv
import errno
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from urllib.parse import parse_qs, urlparse
from xml.etree import ElementTree as ET


APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
STATIC_DIR = APP_DIR / "static"
RUNS_DIR = ROOT / "runs"
OLD_DATA_DIR = APP_DIR / "data"
RUN_NAME: str | None = None
STATE_LOCK = RLock()
CATALOG_LOCK = Lock()
WORKBOOK = ROOT / "reference" / "Whittle_LBTO_Planner_Nov13_2025.xlsx"
SCRAPER = APP_DIR / "lbt_selenium_extractor.py"

INSTRUMENT_SHEETS = {"SHARK-V", "MODS", "LUCI", "LBC", "PEPSI", "PEPSI BHB", "PEPSI (2)", "PEPSI Nov 16", "P-POL"}
INSTRUMENT_ORDER = ["MODS", "SHARK-V", "LUCI", "LBC", "PEPSI", "P-POL"]


def run_directories(name: str | None) -> tuple[Path, Path]:
    """Return the state and input directories, including pre-reorganization runs."""
    if name:
        directory = RUNS_DIR / name
        old_directory = OLD_DATA_DIR / "runs" / name
        if not directory.exists() and old_directory.is_dir():
            directory = old_directory
        return directory, directory

    directory = RUNS_DIR / "_legacy"
    if not directory.exists() and (
        (OLD_DATA_DIR / "state.json").is_file()
        or (ROOT / "Example_Readmes").is_dir()
        or any(ROOT.glob("lbt_targets_*"))
        or any(ROOT.glob("readme_files_*"))
    ):
        return OLD_DATA_DIR, ROOT
    return directory, directory


DATA_DIR, INPUT_DIR = run_directories(None)
STATE_FILE = DATA_DIR / "state.json"


def run_name(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", value):
        raise argparse.ArgumentTypeError(
            "run names must start with a lowercase letter or digit and contain up to 40 lowercase letters, digits, hyphens, or underscores"
        )
    return value


@contextmanager
def lock_named_run():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Keep the same lock file across launches. The OS releases the lock when the server exits.
    with (DATA_DIR / ".planner.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise SystemExit(f"Run {RUN_NAME!r} is already open in another planner server.") from exc
        yield


def utc_stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def stable_id(*parts: Any) -> str:
    text = "|".join("" if p is None else str(p).strip().lower() for p in parts)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:14]


def safe_float(value: Any) -> float | None:
    if value in (None, "", "Not available"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def hms_to_deg(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if not text:
        return None
    if ":" in text:
        parts = [safe_float(p) or 0.0 for p in text.split(":")]
        if len(parts) >= 2:
            h = parts[0]
            m = parts[1]
            s = parts[2] if len(parts) > 2 else 0.0
            return 15.0 * (h + m / 60.0 + s / 3600.0)
    x = safe_float(text)
    if x is None:
        return None
    # Workbook convention is h.mm, not decimal hours.
    sign = -1 if x < 0 else 1
    ax = abs(x)
    hour = math.floor(ax)
    minute = round((ax - hour) * 100.0, 8)
    if minute >= 60:
        return sign * 15.0 * ax
    return sign * 15.0 * (hour + minute / 60.0)


def dms_to_deg(value: Any) -> float | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    if not text:
        return None
    if ":" in text:
        sign = -1 if text.startswith("-") else 1
        clean = text.replace("+", "").replace("-", "")
        parts = [safe_float(p) or 0.0 for p in clean.split(":")]
        if len(parts) >= 2:
            d = parts[0]
            m = parts[1]
            s = parts[2] if len(parts) > 2 else 0.0
            return sign * (d + m / 60.0 + s / 3600.0)
    x = safe_float(text)
    if x is None:
        return None
    sign = -1 if x < 0 else 1
    ax = abs(x)
    deg = math.floor(ax)
    minute = round((ax - deg) * 100.0, 8)
    if minute >= 60:
        return x
    return sign * (deg + minute / 60.0)


def deg_to_hms(ra_deg: float | None) -> str:
    if ra_deg is None:
        return ""
    total_seconds = round(((ra_deg / 15.0) % 24.0) * 3600.0, 1)
    if total_seconds >= 24 * 3600:
        total_seconds -= 24 * 3600
    h = int(total_seconds // 3600)
    m = int((total_seconds % 3600) // 60)
    s = total_seconds - h * 3600 - m * 60
    return f"{h:02d}:{m:02d}:{s:04.1f}"


def deg_to_dms(dec_deg: float | None) -> str:
    if dec_deg is None:
        return ""
    sign = "-" if dec_deg < 0 else "+"
    total_seconds = round(abs(dec_deg) * 3600.0, 1)
    d = int(total_seconds // 3600)
    m = int((total_seconds % 3600) // 60)
    s = total_seconds - d * 3600 - m * 60
    return f"{sign}{d:02d}:{m:02d}:{s:04.1f}"


def normalize_instrument(value: Any) -> str:
    text = (str(value or "")).upper()
    if "LUCI" in text:
        return "LUCI"
    if "LBC" in text:
        return "LBC"
    if "PEPSI" in text:
        return "PEPSI"
    if "MODS" in text:
        return "MODS"
    shark = re.search(r"(?:^|[^A-Z0-9])SHARK[ _-]?(VIS|NIR|V)(?![A-Z0-9])", text)
    if shark:
        return "SHARK-NIR" if shark.group(1) == "NIR" else "SHARK-V"
    if text.strip() == "SHARK":
        return "SHARK-V"
    if "P-POL" in text or "PPOL" in text:
        return "P-POL"
    return str(value or "Unknown").strip() or "Unknown"


def derive_partner(program: Any) -> str:
    text = str(program or "").strip()
    if not text:
        return ""
    if "_" in text:
        return text.split("_", 1)[0]
    if "-" in text and text.split("-", 1)[0].isalpha():
        return text.split("-", 1)[0]
    return text


def instrument_sort_key(name: str) -> tuple[int, str]:
    try:
        return (INSTRUMENT_ORDER.index(name), name)
    except ValueError:
        return (99, name)


@dataclass
class XlsxSheet:
    name: str
    path: str


def _xlsx_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    try:
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    except KeyError:
        return []
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    strings: list[str] = []
    for si in root.findall("s:si", ns):
        texts = [t.text or "" for t in si.findall(".//s:t", ns)]
        strings.append("".join(texts))
    return strings


def _xlsx_sheets(zf: zipfile.ZipFile) -> list[XlsxSheet]:
    ns = {
        "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    }
    wb = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_map = {}
    for rel in rels.findall("rel:Relationship", ns):
        target = rel.attrib.get("Target", "")
        if not target.startswith("/"):
            target = "xl/" + target
        rel_map[rel.attrib["Id"]] = target.lstrip("/")
    out: list[XlsxSheet] = []
    for sheet in wb.findall("m:sheets/m:sheet", ns):
        name = sheet.attrib.get("name", "")
        rid = sheet.attrib.get(f"{{{ns['r']}}}id")
        if rid in rel_map:
            out.append(XlsxSheet(name=name, path=rel_map[rid]))
    return out


def _cell_value(cell: ET.Element, shared: list[str]) -> Any:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    typ = cell.attrib.get("t")
    value_el = cell.find("m:v", ns)
    inline_el = cell.find("m:is/m:t", ns)
    if inline_el is not None:
        return inline_el.text or ""
    if value_el is None:
        return None
    raw = value_el.text or ""
    if typ == "s":
        idx = int(raw)
        return shared[idx] if 0 <= idx < len(shared) else ""
    if typ == "b":
        return raw == "1"
    try:
        num = float(raw)
        return int(num) if num.is_integer() else num
    except ValueError:
        return raw


def read_xlsx_targets(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    targets: list[dict[str, Any]] = []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as zf:
        shared = _xlsx_shared_strings(zf)
        for sheet in _xlsx_sheets(zf):
            if sheet.name not in INSTRUMENT_SHEETS:
                continue
            instrument = normalize_instrument(sheet.name)
            root = ET.fromstring(zf.read(sheet.path))
            rows: dict[int, dict[str, Any]] = {}
            for c in root.findall(".//m:c", ns):
                ref = c.attrib.get("r", "")
                m = re.match(r"([A-Z]+)([0-9]+)", ref)
                if not m:
                    continue
                col, row_text = m.group(1), m.group(2)
                row = int(row_text)
                if row < 5 or row > 200:
                    continue
                if col not in {"V", "W", "X", "Y", "Z", "AA", "AB", "AC", "AD"}:
                    continue
                rows.setdefault(row, {})[col] = _cell_value(c, shared)
            for row, vals in sorted(rows.items()):
                name = str(vals.get("W") or "").strip()
                if not name or name.lower() in {"moon", "target name"}:
                    continue
                ra_deg = hms_to_deg(vals.get("AA"))
                dec_deg = dms_to_deg(vals.get("AB"))
                if ra_deg is None or dec_deg is None:
                    continue
                target = {
                    "id": stable_id("xlsx", sheet.name, name, vals.get("AA"), vals.get("AB")),
                    "source": "workbook",
                    "sourceSheet": sheet.name,
                    "instrument": instrument,
                    "displayInstrument": sheet.name,
                    "targetName": name,
                    "programName": str(vals.get("X") or "").strip(),
                    "partner": str(vals.get("X") or "").strip(),
                    "priority": safe_float(vals.get("Y")),
                    "status": str(vals.get("Z") or "").strip().lower(),
                    "raDeg": ra_deg,
                    "decDeg": dec_deg,
                    "raText": deg_to_hms(ra_deg),
                    "decText": deg_to_dms(dec_deg),
                    "visitHours": safe_float(vals.get("AC")),
                    "haLimitHours": safe_float(vals.get("AD")),
                    "notes": "",
                    "readmeId": "",
                    "observedAt": "",
                }
                targets.append(target)
    return targets


def parse_readme(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    compact = text.replace("\r\n", "\n")

    def first(pattern: str) -> str:
        m = re.search(pattern, compact, re.MULTILINE | re.IGNORECASE)
        return m.group(1).strip() if m else ""

    project = first(r"^\s*Project ID:\s*(.+)$")
    title = first(r"^\s*Title:\s*(.+)$")
    instrument_raw = first(r"^\s*Instrument:\s*(.+)$")
    partner = first(r"^\s*Partner:\s*(.+)$")
    pi = first(r"^\s*PI:\s*(.+)$")
    if not pi:
        m = re.search(r"^\s*PI:\s*\n\s*(.+)$", compact, re.MULTILINE | re.IGNORECASE)
        pi = m.group(1).strip() if m else ""
    conditions = ""
    m = re.search(r"Conditions Required:\s*(.*?)(?:\n\s*\n[A-Z][A-Za-z ]+:|\n[-]{4,}|\Z)", compact, re.S | re.I)
    if m:
        conditions = re.sub(r"\n\s+", "\n", m.group(1).strip())
    instructions = ""
    m = re.search(r"(?:Observing Instructions|Instructions):\s*(.*?)(?:\n\s*(?:Calibrations|Finding Charts|Special Instructions|Manifest):|\Z)", compact, re.S | re.I)
    if m:
        instructions = re.sub(r"\n{3,}", "\n\n", m.group(1).strip())

    instrument = normalize_instrument(instrument_raw or path.name)
    rid = stable_id("readme", path.name, project, instrument)
    return {
        "id": rid,
        "filename": path.name,
        "path": str(path.relative_to(INPUT_DIR)),
        "projectId": project,
        "title": title,
        "instrument": instrument,
        "instrumentRaw": instrument_raw,
        "partner": partner,
        "pi": pi,
        "conditions": conditions,
        "instructions": instructions,
        "targetPriorities": extract_readme_target_priorities(compact),
        "text": compact,
    }


def extract_readme_target_priorities(text: str) -> dict[str, float]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Some PEPSI readmes list the star's rank alongside its hour-angle range.
    # An explicit Priority column takes precedence when both formats occur.
    priorities = {
        source_id: float(rank)
        for source_id, rank in re.findall(
            r"^[ \t]*Gaia[ \t]+DR3[ \t]+(\d+)[ \t]+HA[ \t]*=[^\n(]+\(P(\d+)"
            r"(?=[, \t)])[^\n)]*\)[ \t]*$",
            text,
            re.IGNORECASE | re.MULTILINE,
        )
    }
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if not looks_like_priority_header(line):
            continue
        rows = lines[idx + 1: idx + 180]
        if "," in line:
            priorities.update(parse_delimited_priority_rows(line, rows, ","))
        elif "\t" in line:
            priorities.update(parse_delimited_priority_rows(line, rows, "\t"))
        else:
            priorities.update(parse_fixed_width_priority_rows(line, rows))
    return priorities


def looks_like_priority_header(line: str) -> bool:
    lower = line.lower()
    if "target" not in lower and "gaia" not in lower:
        return False
    if "sorted by priority" in lower or "prioritized by" in lower:
        return False
    if "," in line and line.count(",") < 3:
        return False
    if "\t" in line and line.count("\t") < 3:
        return False
    if "target list" in lower and not re.search(r"\b(ra|dec|j2000|source id|priority|pri)\b", lower):
        return False
    if "," not in line and "\t" not in line and not re.search(r"\b(ra|dec|j2000|source id)\b", lower):
        return False
    return bool(re.search(r"\b(priority|pri)\b", lower))


def parse_delimited_priority_rows(header: str, rows: list[str], delimiter: str) -> dict[str, float]:
    try:
        header_cols = next(csv.reader([header], delimiter=delimiter))
    except csv.Error:
        return {}
    clean = [re.sub(r"\s+", " ", c.strip().lower()) for c in header_cols]
    target_idx = next((i for i, c in enumerate(clean) if "target" in c or "source id" in c), None)
    priority_idx = next((i for i, c in enumerate(clean) if re.search(r"\b(priority|pri)\b", c)), None)
    if target_idx is None or priority_idx is None:
        return {}
    out: dict[str, float] = {}
    for row in rows:
        # A blank line can separate observing setups for different targets.
        # End the table when prose resumes.
        if set(row.strip()) <= {"-", "=", " "}:
            continue
        try:
            cols = next(csv.reader([row], delimiter=delimiter))
        except csv.Error:
            continue
        if len(cols) <= max(target_idx, priority_idx):
            if out:
                break
            continue
        name = cols[target_idx].strip()
        priority = safe_float(cols[priority_idx])
        key = normalize_target_key(name)
        if key and priority is not None:
            out[key] = priority
    return out


def parse_fixed_width_priority_rows(header: str, rows: list[str]) -> dict[str, float]:
    lower = header.lower()
    pri_match = re.search(r"\b(priority|pri)\b", lower)
    if not pri_match:
        return {}
    pri_start = pri_match.start()
    later_headers = [m.start() for m in re.finditer(r"\S+", header) if m.start() > pri_start]
    pri_end = later_headers[0] if later_headers else pri_start + 12
    columns = lower.split()
    pepsi_table = columns[:4] == ["target", "name", "ra", "dec"] and columns[-4:] == [
        "snr_b", "snr_r", "priority", "notes",
    ]
    priority_after_ra = columns.index("priority") - columns.index("ra") if pepsi_table else None
    out: dict[str, float] = {}
    for row in rows:
        stripped = row.strip()
        if not stripped:
            if out:
                break
            continue
        if set(stripped) <= {"-", "=", " "}:
            continue
        if re.search(r"\b(calibrations|finding charts|special instructions|manifest|created)\b", stripped, re.I):
            break
        if priority_after_ra is not None:
            # These PEPSI rows have variable-length names and uneven padding. RA
            # marks the start of the columns that precede the free-text notes.
            coordinates = re.search(r"\s+(?=\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\s+[+-]\d{1,2}:)", stripped)
            if coordinates is None:
                continue
            name = stripped[:coordinates.start()]
            fields = stripped[coordinates.end():].split(maxsplit=priority_after_ra + 1)
            priority = safe_float(fields[priority_after_ra]) if len(fields) > priority_after_ra else None
        else:
            name = first_table_token(stripped)
            priority_text = row[pri_start:pri_end].strip()
            priority = safe_float(priority_text)
            if priority is None and (not priority_text or re.fullmatch(r"[-\s]+", priority_text)):
                priority = fallback_priority_from_row(stripped, header)
        key = normalize_target_key(name)
        if key and priority is not None:
            out[key] = priority
    return out


def first_table_token(line: str) -> str:
    tokens = line.split()
    if not tokens:
        return ""
    if tokens[0].strip("#").isdigit() and len(tokens) > 1:
        return tokens[1]
    if len(tokens) >= 3 and tokens[0].lower() == "gaia" and tokens[1].lower() == "dr3":
        return tokens[2]
    if len(tokens) >= 2 and tokens[0].upper() in {"TIC", "HIP", "HD"}:
        return f"{tokens[0]}{tokens[1]}"
    return tokens[0]


def fallback_priority_from_row(line: str, header: str) -> float | None:
    tokens = line.split()
    if not tokens:
        return None
    lower = header.lower()
    if re.search(r"\bpri\b", lower) and len(tokens) >= 4:
        # Tables like OSU_PANTERA put Pri immediately before exposure-time columns.
        for token in reversed(tokens[:-2]):
            value = safe_float(token)
            if value is not None and 0 <= value <= 20:
                return value
    for token in reversed(tokens):
        value = safe_float(token)
        if value is not None and 0 <= value <= 999:
            return value
    return None


def normalize_target_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"\.(xml|fits?|txt|csv|jpeg|jpg|png)$", "", text)
    text = re.sub(r"^gaia\s*dr3\s*", "", text)
    return re.sub(r"[^a-z0-9]+", "", text)


def read_readmes() -> list[dict[str, Any]]:
    files: list[Path] = []
    root = INPUT_DIR
    for directory in [root / "Example_Readmes", *root.glob("readme_files_*")]:
        if directory.exists() and directory.is_dir():
            files.extend(sorted(directory.glob("*.readme")))
            files.extend(sorted(directory.glob("*.txt")))
    seen: set[Path] = set()
    readmes_by_file: dict[tuple[str, str], dict[str, Any]] = {}
    for path in files:
        if path.name == "download_summary.txt" or path in seen:
            continue
        seen.add(path)
        readme = parse_readme(path)
        file_key = (readme.get("filename", "").lower(), readme.get("instrument", ""))
        if should_replace_readme(readmes_by_file.get(file_key), readme):
            readmes_by_file[file_key] = readme
    return sorted(readmes_by_file.values(), key=lambda r: (instrument_sort_key(r.get("instrument", "")), r.get("projectId") or r.get("filename") or ""))


def should_replace_readme(current: dict[str, Any] | None, candidate: dict[str, Any]) -> bool:
    if current is None:
        return True
    current_is_example = str(current.get("path", "")).startswith("Example_Readmes/")
    candidate_is_example = str(candidate.get("path", "")).startswith("Example_Readmes/")
    if current_is_example != candidate_is_example:
        return current_is_example and not candidate_is_example
    current_rank = source_rank(current.get("path", ""))
    candidate_rank = source_rank(candidate.get("path", ""))
    if candidate_rank != current_rank:
        return candidate_rank > current_rank
    return len(candidate.get("text", "")) > len(current.get("text", ""))


def source_rank(value: Any) -> tuple[int, str]:
    text = str(value or "")
    if text.startswith("Example_Readmes/"):
        return (0, "")
    m = re.search(r"(\d{4})_(\d{2})_(\d{2})", text)
    if m:
        return (2, "".join(m.groups()))
    return (1, text)


def read_targets_from_scraper_files() -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    root = INPUT_DIR
    complete_snapshots = set()
    for path in sorted(root.glob("lbt_targets_*.json")):
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        if data.get("complete_snapshot") is True:
            complete_snapshots.add(path.stem)
        fetched_at = data.get("fetched_at_utc")
        for instrument, rows in (data.get("targets_by_instrument") or {}).items():
            for row in rows:
                target = scraper_row_to_target(row, instrument, f"json:{path.name}")
                if fetched_at:
                    target["snapshotFetchedAt"] = fetched_at
                targets.append(target)
    for path in sorted(root.glob("lbt_targets_*_*.csv")):
        if path.stem.rsplit("_", 1)[0] in complete_snapshots:
            continue
        instrument = path.stem.split("_")[-1].upper()
        with path.open(newline="", encoding="utf-8", errors="replace") as fh:
            for row in csv.DictReader(fh):
                targets.append(scraper_row_to_target(row, instrument, f"csv:{path.name}"))
    return targets


def scraper_row_to_target(row: dict[str, Any], instrument_hint: str, source: str) -> dict[str, Any]:
    ra_deg = hms_to_deg(row.get("ra") or row.get("RA"))
    dec_deg = dms_to_deg(row.get("dec") or row.get("Dec"))
    instrument = normalize_instrument(row.get("instrument") or instrument_hint)
    name = row.get("target_name") or row.get("targetName") or row.get("object") or "Unknown"
    program = row.get("program_name") or row.get("programName") or ""
    partner = row.get("partner") or row.get("Partner") or derive_partner(program)
    duration = safe_float(row.get("duration"))
    visit = duration / 60.0 if duration and duration > 10 else duration
    return {
        "id": stable_id(source, instrument, name, ra_deg, dec_deg),
        "source": source,
        "sourceSheet": "",
        "instrument": instrument,
        "displayInstrument": instrument,
        "targetName": str(name).strip(),
        "programName": str(program).strip(),
        "partner": str(partner).strip(),
        "priority": safe_float(row.get("priority")),
        "prioritySource": "osurc",
        "status": "",
        "raDeg": ra_deg,
        "decDeg": dec_deg,
        "raText": deg_to_hms(ra_deg),
        "decText": deg_to_dms(dec_deg),
        "visitHours": visit,
        "haLimitHours": None,
        "notes": "",
        "readmeId": "",
        "readmeLink": row.get("readme_link") or row.get("readmeLink") or "",
        "visibilityLink": row.get("visibility_link") or row.get("visibilityLink") or "",
        "photometric": row.get("photometric") or "",
        "fwhm": safe_float(row.get("fwhm")),
        "observedAt": "",
    }


def attach_readmes(targets: list[dict[str, Any]], readmes: list[dict[str, Any]]) -> None:
    by_inst: dict[str, list[dict[str, Any]]] = {}
    for readme in readmes:
        by_inst.setdefault(readme["instrument"], []).append(readme)
    for target in targets:
        if target.get("readmeId"):
            continue
        candidates = by_inst.get(target.get("instrument"), [])
        program = (target.get("programName") or "").lower()
        name = (target.get("targetName") or "").lower()
        best = None
        for readme in candidates:
            blob = " ".join([readme.get("filename", ""), readme.get("projectId", ""), readme.get("title", "")]).lower()
            text_blob = (blob + " " + readme.get("text", "")).lower()
            if program and token_match(program, blob if len(program) < 3 else text_blob):
                best = readme
                break
            if name and token_match(name, text_blob):
                best = readme
                break
        if best:
            target["readmeId"] = best["id"]
            if best.get("partner") and (not target.get("partner") or target.get("partner") == target.get("programName")):
                target["partner"] = best["partner"]
            readme_priority = readme_priority_for_target(target, best)
            if readme_priority is not None:
                target["priority"] = readme_priority
                target["prioritySource"] = f"readme:{best.get('projectId') or best.get('filename')}"
        if not target.get("partner") or target.get("partner") == target.get("programName"):
            target["partner"] = derive_partner(target.get("programName"))


def readme_priority_for_target(target: dict[str, Any], readme: dict[str, Any]) -> float | None:
    priorities = readme.get("targetPriorities") or {}
    if not priorities:
        return None
    names = [
        target.get("targetName", ""),
        target.get("object", ""),
        target.get("raText", ""),
    ]
    for name in names:
        key = normalize_target_key(name)
        if key and key in priorities:
            return safe_float(priorities[key])
    target_key = normalize_target_key(target.get("targetName", ""))
    if target_key:
        for key, value in priorities.items():
            if key and (target_key in key or key in target_key):
                return safe_float(value)
    return None


def token_match(needle: str, haystack: str) -> bool:
    clean = (needle or "").strip().lower()
    if not clean:
        return False
    return re.search(rf"(^|[^a-z0-9]){re.escape(clean)}([^a-z0-9]|$)", haystack, re.I) is not None


def merge_targets(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, ...], dict[str, Any]] = {}
    for group in groups:
        for target in group:
            key = target_identity(target)
            current = by_key.get(key)
            if current is None:
                by_key[key] = target
            elif should_replace_target(current, target):
                by_key[key] = merge_target_records(current, target)
            else:
                by_key[key] = merge_target_records(target, current)
    targets = []
    used_ids = set()
    for key, target in by_key.items():
        target_id = target.get("id")
        if not target_id or target_id in used_ids:
            target_id = stable_id("target", *key)
            while target_id in used_ids:
                target_id = stable_id(target_id, *key)
            target = {**target, "id": target_id}
        used_ids.add(target_id)
        targets.append(target)
    return targets


def should_replace_target(current: dict[str, Any], candidate: dict[str, Any]) -> bool:
    return target_source_rank(candidate) >= target_source_rank(current)


def target_source_rank(target: dict[str, Any]) -> tuple[bool, str, str, int, str]:
    text = str(target.get("source") or "")
    fetched_at = str(target.get("snapshotFetchedAt") or "")
    m = re.search(r"(\d{4})_(\d{2})_(\d{2})", text)
    date_rank = "".join(m.groups()) if m else ""
    if text.startswith("json:"):
        kind_rank = 3
    elif text.startswith("csv:"):
        kind_rank = 2
    elif text.startswith("browser-json"):
        kind_rank = 1
    elif text.startswith("browser-csv"):
        kind_rank = 0
    else:
        kind_rank = 1
    return (text == "manual", fetched_at, date_rank, kind_rank, text)


def merge_target_records(older: dict[str, Any], newer: dict[str, Any]) -> dict[str, Any]:
    merged = dict(newer)
    for key in ["status", "notes", "observedAt", "manualOrder", "readmeId", "prioritySource"]:
        if older.get(key) not in (None, "") and newer.get(key) in (None, ""):
            merged[key] = older[key]
    if older.get("priority") not in (None, "") and newer.get("priority") in (None, ""):
        merged["priority"] = older["priority"]
    return merged


def target_identity(target: dict[str, Any]) -> tuple[str, ...]:
    instrument = normalize_instrument(target.get("instrument"))
    name = str(target.get("targetName", "")).strip().lower()
    program = str(target.get("programName", "")).strip().lower()
    if name and name != "unknown":
        return (instrument, program, name)
    ra = target.get("raDeg")
    dec = target.get("decDeg")
    return (
        instrument,
        program,
        str(round(float(ra) if ra is not None else -999.0, 2)),
        str(round(float(dec) if dec is not None else -999.0, 2)),
    )


def sequence_target_id(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and entry.get("type") != "overhead":
        target_id = entry.get("targetId") or entry.get("id")
        return target_id if isinstance(target_id, str) else ""
    return ""


def remap_target_references(state: dict[str, Any], old_targets: list[dict[str, Any]]) -> None:
    targets_by_key = {target_identity(t): t["id"] for t in state["targets"]}
    target_ids = set(targets_by_key.values())
    id_map = {}
    for target in old_targets:
        if target.get("id"):
            id_map.setdefault(target["id"], targets_by_key.get(target_identity(target), ""))
    seen = set()
    sequence = []
    for entry in state.get("sequence") or []:
        if isinstance(entry, dict) and entry.get("type") == "overhead":
            minutes = safe_float(entry.get("minutes"))
            if not minutes or not math.isfinite(minutes):
                minutes = 30
            overhead = {"type": "overhead", "minutes": max(1, minutes)}
            if isinstance(entry.get("id"), str) and entry["id"]:
                overhead["id"] = entry["id"]
            sequence.append(overhead)
            continue
        old_id = sequence_target_id(entry)
        target_id = id_map.get(old_id, old_id)
        if target_id in target_ids and target_id not in seen:
            sequence.append(target_id)
            seen.add(target_id)
    state["sequence"] = sequence
    state["meta"] = state.get("meta") or {}
    meta = state["meta"]
    selected = meta.get("selectedTargetId")
    if isinstance(selected, str):
        selected = id_map.get(selected, selected)
        meta["selectedTargetId"] = selected if selected in target_ids else ""


def readme_identity(readme: dict[str, Any]) -> tuple[str, str]:
    return (
        str(readme.get("filename") or "").strip().lower(),
        normalize_instrument(readme.get("instrument")),
    )


def build_initial_state() -> dict[str, Any]:
    readmes = read_readmes()
    # Do not silently seed the live planner from the Excel workbook.
    # The workbook parser is kept for future import support, but the default
    # observing target list should reflect OSURC scraper output only.
    targets = merge_targets(read_targets_from_scraper_files())
    attach_readmes(targets, readmes)
    target_instruments = sorted({t["instrument"] for t in targets}, key=instrument_sort_key)
    instruments = sorted(set(target_instruments) | {r["instrument"] for r in readmes}, key=instrument_sort_key)
    return {
        "version": 1,
        "updatedAt": utc_stamp(),
        "meta": {
            "siteName": "Large Binocular Telescope",
            "latitudeDeg": 32.7013,
            "longitudeDeg": -109.8891,
            "elevationM": 3269,
            "date": time.strftime("%Y-%m-%d", time.gmtime()),
            "timezone": "UTC",
            "selectedLocalTime": time.strftime("%Y-%m-%dT%H:%M", time.gmtime()),
            "activeInstrument": target_instruments[0] if target_instruments else (instruments[0] if instruments else "PEPSI"),
        },
        "targets": targets,
        "readmes": readmes,
        "sequence": [],
    }


def carry_observer_state(new_state: dict[str, Any], old_state: dict[str, Any]) -> dict[str, Any]:
    if not old_state:
        return new_state
    old_meta = old_state.get("meta") or {}
    new_meta = new_state.setdefault("meta", {})
    for key in [
        "date", "timezone", "selectedLocalTime", "activeInstrument", "activeView",
        "sortKey", "sortDir", "atm", "activeReadmeId", "altitudeMode",
        "sequenceStartUtc", "selectedTargetId",
    ]:
        if key in old_meta:
            new_meta[key] = old_meta[key]

    old_targets = old_state.get("targets", [])
    old_targets_by_key = {target_identity(t): t for t in old_targets}
    fresh_keys = {target_identity(t) for t in new_state["targets"]}
    queued_ids = {sequence_target_id(entry) for entry in old_state.get("sequence") or []}
    retained_targets = [
        t for t in old_targets
        if t.get("source") == "manual"
        or (target_identity(t) not in fresh_keys
            and (str(t.get("source", "")).startswith("browser-")
                 or t.get("id") in queued_ids
                 or t.get("prioritySource") == "manual"
                 or t.get("status") not in (None, "", "todo")
                 or t.get("notes") or t.get("observedAt")))
    ]
    for target in new_state["targets"]:
        old = old_targets_by_key.get(target_identity(target))
        if not old:
            continue
        for key in ["status", "notes", "observedAt", "manualOrder", "readmeId"]:
            if key in old and old.get(key) not in (None, ""):
                target[key] = old[key]
        if old.get("prioritySource") == "manual":
            target["priority"] = old.get("priority")
            target["prioritySource"] = "manual"

    new_state["targets"] = merge_targets(new_state["targets"], retained_targets)
    new_state["sequence"] = old_state.get("sequence") or []
    remap_target_references(new_state, old_targets)

    old_readmes_by_id = {r.get("id"): r for r in old_state.get("readmes", []) if r.get("id")}
    old_readmes_by_key = {readme_identity(r): r for r in old_state.get("readmes", [])}
    readme_id_map: dict[str, str] = {}
    for readme in new_state.get("readmes", []):
        old = old_readmes_by_id.get(readme.get("id")) or old_readmes_by_key.get(readme_identity(readme))
        if old and old.get("id") and readme.get("id"):
            readme_id_map[old["id"]] = readme["id"]
    if readme_id_map:
        for target in new_state.get("targets", []):
            if target.get("readmeId") in readme_id_map:
                target["readmeId"] = readme_id_map[target["readmeId"]]

    old_notes = old_state.get("readmeNotes") or {}
    if old_notes:
        new_notes = dict(new_state.get("readmeNotes") or {})
        for old_id, note in old_notes.items():
            new_notes[readme_id_map.get(old_id, old_id)] = note
        new_state["readmeNotes"] = new_notes
    if old_meta.get("activeReadmeId"):
        new_meta["activeReadmeId"] = readme_id_map.get(old_meta["activeReadmeId"], old_meta["activeReadmeId"])
    return new_state


def load_state() -> dict[str, Any]:
    with STATE_LOCK:
        if STATE_FILE.exists():
            try:
                state = json.loads(STATE_FILE.read_text())
                targets = state.get("targets", [])
                keys = {target_identity(t) for t in targets}
                ids = {t.get("id") for t in targets if t.get("id")}
                if len(keys) != len(targets) or len(ids) != len(targets):
                    save_state(state)
                return state
            except json.JSONDecodeError:
                pass
        state = build_initial_state()
        save_state(state)
        return state


def save_state(state: dict[str, Any]) -> None:
    with STATE_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        state.pop("runName", None)
        targets = state.get("targets", [])
        state["targets"] = merge_targets(targets)
        remap_target_references(state, targets)
        state["updatedAt"] = utc_stamp()
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)


def state_revision(state: dict[str, Any]) -> int:
    return state.get("revision", 0)


def revision_matches(expected: str | None, state: dict[str, Any]) -> bool:
    return expected is None or expected == str(state_revision(state))


def refresh_state(expected_revision: str | None = None) -> dict[str, Any] | None:
    state = build_initial_state()
    with STATE_LOCK:
        old_state = load_state()
        if not revision_matches(expected_revision, old_state):
            return None
        carry_observer_state(state, old_state)
        state["revision"] = state_revision(old_state) + 1
        save_state(state)
    return state


class Handler(SimpleHTTPRequestHandler):
    server_version = "LBTPlanner/0.1"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def translate_path(self, path: str) -> str:
        path = urlparse(path).path
        return super().translate_path("/index.html" if path == "/" else path.removeprefix("/static/"))

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def require_active_run(self) -> bool:
        requested = self.headers.get("X-LBT-Run")
        if requested == (RUN_NAME or "-") or (RUN_NAME is None and requested is None):
            return True
        self.send_json(
            {"ok": False, "error": "The server switched observing runs. Export any unsaved edits before reloading."},
            HTTPStatus.PRECONDITION_FAILED,
        )
        return False

    def send_state_conflict(self) -> None:
        self.send_json({"ok": False, "error": "Another planner tab updated the run."}, HTTPStatus.CONFLICT)

    def try_catalog_lock(self) -> bool:
        if CATALOG_LOCK.acquire(blocking=False):
            return True
        self.send_json(
            {"ok": False, "error": "An OSURC update or catalog refresh is already running."},
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
        return False

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            self.send_json({**load_state(), "runName": RUN_NAME})
            return
        if parsed.path == "/api/rebuild":
            if not self.require_active_run():
                return
            if not self.try_catalog_lock():
                return
            try:
                state = refresh_state(self.headers.get("X-LBT-State-Revision"))
            finally:
                CATALOG_LOCK.release()
            if state is None:
                self.send_state_conflict()
            else:
                self.send_json({**state, "runName": RUN_NAME})
            return
        return super().do_GET()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/state":
            if not self.require_active_run():
                return
            state = self.read_json()
            with STATE_LOCK:
                old_state = load_state()
                if not revision_matches(self.headers.get("X-LBT-State-Revision"), old_state):
                    self.send_state_conflict()
                    return
                state["revision"] = state_revision(old_state) + 1
                save_state(state)
            self.send_json({"ok": True, "updatedAt": state["updatedAt"], "revision": state["revision"]})
            return
        if parsed.path == "/api/run-scraper":
            if not self.require_active_run():
                return
            payload = self.read_json()
            date = str(payload.get("date") or "").strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
                self.send_json({"ok": False, "error": "Expected date YYYY-MM-DD"}, HTTPStatus.BAD_REQUEST)
                return
            if not getattr(sys, "frozen", False) and not SCRAPER.exists():
                self.send_json({"ok": False, "error": "lbt_selenium_extractor.py not found"}, HTTPStatus.NOT_FOUND)
                return
            if not self.try_catalog_lock():
                return
            try:
                result, status = self.run_scraper(payload, date)
            finally:
                CATALOG_LOCK.release()
            self.send_json(result, status)
            return
        self.send_json({"ok": False, "error": "Unknown endpoint"}, HTTPStatus.NOT_FOUND)

    def run_scraper(self, payload: dict[str, Any], date: str) -> tuple[dict[str, Any], HTTPStatus]:
        command = [sys.executable, "--scrape", date] if getattr(sys, "frozen", False) else [
            sys.executable, str(SCRAPER), date,
        ]
        try:
            result = subprocess.run(
                command,
                cwd=INPUT_DIR,
                capture_output=True,
                text=True,
                timeout=600,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR

        response = {
            "ok": result.returncode == 0,
            "returncode": result.returncode,
            "stdout": result.stdout[-12000:],
            "stderr": result.stderr[-12000:],
        }
        if response["ok"] and payload.get("refresh") is not False:
            state = refresh_state()
            if state is not None:
                response["state"] = {**state, "runName": RUN_NAME}
        return response, HTTPStatus.OK


def main(handler: type[Handler] = Handler) -> None:
    global ROOT, RUNS_DIR, OLD_DATA_DIR, WORKBOOK, RUN_NAME, DATA_DIR, INPUT_DIR, STATE_FILE

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--run", metavar="NAME", type=run_name, help="create or resume a named observing run")
    parser.add_argument("--data-dir", type=Path, help="directory containing runs and reference files")
    args = parser.parse_args()
    if args.data_dir is not None:
        ROOT = args.data_dir.expanduser().resolve()
        RUNS_DIR = ROOT / "runs"
        OLD_DATA_DIR = ROOT / "data"
        WORKBOOK = ROOT / "reference" / WORKBOOK.name
    RUN_NAME = args.run
    DATA_DIR, INPUT_DIR = run_directories(RUN_NAME)
    STATE_FILE = DATA_DIR / "state.json"

    run_lock = lock_named_run() if RUN_NAME else nullcontext()
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as httpd, run_lock:
        load_state()
        print(f"LBT observing planner: http://127.0.0.1:{httpd.server_port}", flush=True)
        if RUN_NAME:
            print(f"Run {RUN_NAME}: {DATA_DIR}", flush=True)
        httpd.serve_forever()


if __name__ == "__main__":
    main()
