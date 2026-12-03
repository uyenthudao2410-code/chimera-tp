"""CHIMERA Universal App-Organ Harness Engine (CLI-Anything++ for Asymmetric Multi-Node Mesh).

Turns both open-source and closed-source desktop software (Excel/OpenXML, Word/OpenXML,
AutoCAD Headless accoreconsole.exe + DXF BOQ, LibreOffice, FFmpeg, Blender, etc.) into
deterministic JSON agent organs with:
  1. Zero-Source Assimilation  — real OpenXML ZIP DOM, ASCII DXF geometry/BOQ, and Windows
                                 AutoCAD accoreconsole.exe headless execution (no GUI hijack).
  2. Cryptographic Ctrl+Z/Y    — BLAKE2s content-addressed undo/redo + automatic rollback &
                                 Negative VSA Repeller minting on invariant violation.
  3. Multiverse Dry-Run Race   — clones files into isolated CoW temp arenas, races N plans,
                                 audits invariants (#REF!, corrupt ZIP, lost CAD entities),
                                 and atomically swaps ONLY the verified winner.
  4. Passive Workflow Spore    — diffs (before, after) real user files (.xlsx/.docx/.dxf)
                                 into reusable parameterized JSON Macro Spores.
  5. Cross-Body Mesh Dispatch  — forwards unavailable local organs (e.g., Linux svhome ->
                                 Windows win-desktop AutoCAD) via authenticated Mycelium peer.

Zero heavy dependencies (100% Python stdlib), 0 B boot RSS (lazy), Law 6 (6 MCP tools) &
Law 7 (< 80 MiB RSS) compliant.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from xml.etree import ElementTree as ET
import zipfile
from typing import Any, Callable

from ._table_xlsx import text_workbook

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_EXCEL_ERRORS = frozenset({"#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!"})
_CELL_REF_RE = re.compile(r"^([A-Z]{1,3})(\d{1,7})$")


def _blake2s_bytes(data: bytes) -> str:
    return hashlib.blake2s(data, digest_size=32).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.chimera.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _atomic_write_json(path: Path, obj: dict[str, Any]) -> None:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write_bytes(path, raw)


def _col_to_index(col: str) -> int:
    val = 0
    for ch in col.upper():
        val = val * 26 + (ord(ch) - ord("A") + 1)
    return val


def _index_to_col(idx: int) -> str:
    chars: list[str] = []
    n = int(idx)
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def _cell_sort_key(ref: str) -> tuple[int, int]:
    m = _CELL_REF_RE.match(ref.upper())
    if not m:
        return (10**9, 10**9)
    return (int(m.group(2)), _col_to_index(m.group(1)))


# ---------------------------------------------------------------------------
# ORGAN 1: EXCEL / OPENXML HEADLESS ENGINE (Linux + Windows, 100% stdlib)
# ---------------------------------------------------------------------------

class ExcelOpenXmlOrgan:
    """Real OpenXML .xlsx inspector, formula-error auditor, and surgical cell editor."""

    @staticmethod
    def _parse_shared_strings(zf: zipfile.ZipFile) -> list[str]:
        if "xl/sharedStrings.xml" not in zf.namelist():
            return []
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        out: list[str] = []
        for si in root.findall(f"{{{_SHEET_NS}}}si"):
            parts = [t.text or "" for t in si.iter(f"{{{_SHEET_NS}}}t")]
            out.append("".join(parts))
        return out

    @staticmethod
    def _sheet_entries(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
        """Return [(sheet_name, zip_member_path), ...]."""
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            return [(Path(p).stem, p) for p in sheets]
        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rroot.findall(f"{{{_PKG_REL_NS}}}Relationship"):
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if tgt and not tgt.startswith("xl/"):
                    tgt = f"xl/{tgt}"
                rels[rid] = tgt
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        out: list[tuple[str, str]] = []
        for idx, sh in enumerate(wb.findall(f".//{{{_SHEET_NS}}}sheet"), 1):
            sname = sh.attrib.get("name", f"Sheet{idx}")
            rid = sh.attrib.get(f"{{{_REL_NS}}}id", "")
            path = rels.get(rid) or f"xl/worksheets/sheet{idx}.xml"
            if path in names:
                out.append((sname, path))
        return out

    @classmethod
    def _extract_cell_value(cls, cell: ET.Element, shared: list[str]) -> tuple[Any, str | None]:
        ctype = cell.attrib.get("t", "")
        f_el = cell.find(f"{{{_SHEET_NS}}}f")
        formula = f"={f_el.text}" if (f_el is not None and f_el.text) else None
        if ctype == "inlineStr":
            val = "".join(t.text or "" for t in cell.iter(f"{{{_SHEET_NS}}}t"))
            return val, formula
        v_el = cell.find(f"{{{_SHEET_NS}}}v")
        raw_v = v_el.text if v_el is not None else None
        if ctype == "s" and raw_v is not None and raw_v.isdigit():
            idx = int(raw_v)
            return (shared[idx] if 0 <= idx < len(shared) else ""), formula
        if ctype == "b":
            return (raw_v == "1"), formula
        if ctype in ("str", "e"):
            return (raw_v or ""), formula
        if raw_v is not None:
            try:
                num = float(raw_v)
                return (int(num) if num.is_integer() and "." not in raw_v else num), formula
            except ValueError:
                return raw_v, formula
        return (formula if formula is not None else ""), formula

    @classmethod
    def create(cls, path: Path, rows: list[list[Any]]) -> dict[str, Any]:
        str_rows = [["" if v is None else str(v) for v in row] for row in rows]
        data = text_workbook(str_rows)
        _atomic_write_bytes(path, data)
        return {
            "ok": True,
            "path": str(path),
            "rows": len(str_rows),
            "bytes": len(data),
            "blake2s": _blake2s_bytes(data),
        }

    @classmethod
    def inspect(cls, path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        try:
            with zipfile.ZipFile(path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    return {"ok": False, "error": f"corrupt_zip_member:{bad}"}
                shared = cls._parse_shared_strings(zf)
                sheets_meta: list[dict[str, Any]] = []
                formula_errors: list[dict[str, str]] = []
                total_cells = 0
                total_formulas = 0
                for sname, spath in cls._sheet_entries(zf):
                    sroot = ET.fromstring(zf.read(spath))
                    rows_n = 0
                    cells_n = 0
                    forms_n = 0
                    for row in sroot.findall(f".//{{{_SHEET_NS}}}row"):
                        rows_n += 1
                        for cell in row.findall(f"{{{_SHEET_NS}}}c"):
                            cells_n += 1
                            val, formula = cls._extract_cell_value(cell, shared)
                            if formula:
                                forms_n += 1
                            s_val = str(val).strip()
                            if s_val in _EXCEL_ERRORS or cell.attrib.get("t") == "e":
                                formula_errors.append({
                                    "sheet": sname,
                                    "cell": cell.attrib.get("r", "?"),
                                    "error": s_val or "#ERROR!",
                                })
                    total_cells += cells_n
                    total_formulas += forms_n
                    sheets_meta.append({
                        "name": sname,
                        "part": spath,
                        "rows": rows_n,
                        "cells": cells_n,
                        "formulas": forms_n,
                    })
        except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
            return {"ok": False, "error": f"invalid_xlsx:{exc}"}

        return {
            "ok": True,
            "organ": "excel",
            "path": str(path),
            "sheets": sheets_meta,
            "total_cells": total_cells,
            "total_formulas": total_formulas,
            "formula_errors": formula_errors,
            "invariants_ok": len(sheets_meta) > 0 and len(formula_errors) == 0,
        }

    @classmethod
    def read_sheet(cls, path: Path, sheet: str | int = 0, *, max_rows: int = 200) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        with zipfile.ZipFile(path, "r") as zf:
            shared = cls._parse_shared_strings(zf)
            entries = cls._sheet_entries(zf)
            if not entries:
                return {"ok": False, "error": "no_worksheets"}
            chosen = None
            if isinstance(sheet, int):
                if 0 <= sheet < len(entries):
                    chosen = entries[sheet]
            else:
                for ent in entries:
                    if ent[0] == sheet:
                        chosen = ent
                        break
            if chosen is None:
                return {"ok": False, "error": f"sheet_not_found:{sheet}"}
            sname, spath = chosen
            sroot = ET.fromstring(zf.read(spath))
            cells_map: dict[str, Any] = {}
            rows_out: list[dict[str, Any]] = []
            for row in sroot.findall(f".//{{{_SHEET_NS}}}row")[:max_rows]:
                r_idx = int(row.attrib.get("r") or (len(rows_out) + 1))
                r_cells: dict[str, Any] = {}
                for cell in row.findall(f"{{{_SHEET_NS}}}c"):
                    ref = cell.attrib.get("r", "")
                    val, formula = cls._extract_cell_value(cell, shared)
                    r_cells[ref] = val
                    cells_map[ref] = formula if formula else val
                rows_out.append({"row": r_idx, "cells": r_cells})
        return {"ok": True, "sheet": sname, "rows": rows_out, "cells": cells_map}

    @classmethod
    def set_cells(cls, path: Path, updates: dict[str, Any], *, sheet: str | int = 0) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        if not isinstance(updates, dict) or not updates:
            return {"ok": False, "error": "empty_updates"}

        ET.register_namespace("", _SHEET_NS)
        with zipfile.ZipFile(path, "r") as zin:
            entries = cls._sheet_entries(zin)
            if not entries:
                return {"ok": False, "error": "no_worksheets"}
            chosen = entries[sheet] if isinstance(sheet, int) and 0 <= sheet < len(entries) else next(
                (e for e in entries if e[0] == sheet), None
            )
            if chosen is None:
                return {"ok": False, "error": f"sheet_not_found:{sheet}"}
            sname, spath = chosen
            sroot = ET.fromstring(zin.read(spath))
            sdata = sroot.find(f"{{{_SHEET_NS}}}sheetData")
            if sdata is None:
                sdata = ET.SubElement(sroot, f"{{{_SHEET_NS}}}sheetData")

            row_els: dict[int, ET.Element] = {}
            for r_el in sdata.findall(f"{{{_SHEET_NS}}}row"):
                r_num = int(r_el.attrib.get("r") or 0)
                if r_num > 0:
                    row_els[r_num] = r_el

            changed: list[str] = []
            for raw_ref, val in sorted(updates.items(), key=lambda kv: _cell_sort_key(kv[0])):
                ref = str(raw_ref).strip().upper()
                m = _CELL_REF_RE.match(ref)
                if not m:
                    return {"ok": False, "error": f"invalid_cell_ref:{raw_ref}"}
                r_num = int(m.group(2))
                r_el = row_els.get(r_num)
                if r_el is None:
                    r_el = ET.Element(f"{{{_SHEET_NS}}}row", {"r": str(r_num)})
                    row_els[r_num] = r_el
                existing = None
                for c_el in r_el.findall(f"{{{_SHEET_NS}}}c"):
                    if c_el.attrib.get("r", "").upper() == ref:
                        existing = c_el
                        break
                if existing is None:
                    existing = ET.SubElement(r_el, f"{{{_SHEET_NS}}}c", {"r": ref})
                else:
                    style_attr = existing.attrib.get("s")
                    existing.clear()
                    existing.attrib["r"] = ref
                    if style_attr is not None:
                        existing.attrib["s"] = style_attr

                if isinstance(val, bool):
                    existing.attrib["t"] = "b"
                    ET.SubElement(existing, f"{{{_SHEET_NS}}}v").text = "1" if val else "0"
                elif isinstance(val, (int, float)):
                    ET.SubElement(existing, f"{{{_SHEET_NS}}}v").text = str(val)
                else:
                    s_val = "" if val is None else str(val)
                    if s_val.startswith("=") and len(s_val) > 1:
                        ET.SubElement(existing, f"{{{_SHEET_NS}}}f").text = s_val[1:]
                        if any(err in s_val for err in _EXCEL_ERRORS):
                            existing.attrib["t"] = "e"
                            ET.SubElement(existing, f"{{{_SHEET_NS}}}v").text = next(
                                err for err in _EXCEL_ERRORS if err in s_val
                            )
                    elif s_val.strip() in _EXCEL_ERRORS:
                        existing.attrib["t"] = "e"
                        ET.SubElement(existing, f"{{{_SHEET_NS}}}v").text = s_val.strip()
                    else:
                        existing.attrib["t"] = "inlineStr"
                        is_el = ET.SubElement(existing, f"{{{_SHEET_NS}}}is")
                        t_el = ET.SubElement(is_el, f"{{{_SHEET_NS}}}t", {_XML_SPACE: "preserve"})
                        t_el.text = s_val
                changed.append(ref)

            # Keep rows and cells strictly ordered by Excel row/column rules
            sdata[:] = [row_els[k] for k in sorted(row_els)]
            for r_el in sdata:
                r_el[:] = sorted(r_el, key=lambda c: _cell_sort_key(c.attrib.get("r", "")))

            new_sheet_xml = ET.tostring(sroot, encoding="utf-8", xml_declaration=True)
            out_buf = io.BytesIO()
            with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    if info.filename == spath:
                        zout.writestr(info.filename, new_sheet_xml)
                    else:
                        zout.writestr(info, zin.read(info.filename))

        _atomic_write_bytes(path, out_buf.getvalue())
        audit = cls.inspect(path)
        return {
            "ok": bool(audit.get("ok") and audit.get("invariants_ok")),
            "sheet": sname,
            "updated_cells": changed,
            "audit": audit,
        }

    @classmethod
    def export_csv(cls, path: Path, out_csv: Path, *, sheet: str | int = 0) -> dict[str, Any]:
        rd = cls.read_sheet(path, sheet=sheet, max_rows=100_000)
        if not rd.get("ok"):
            return rd
        buf = io.StringIO()
        writer = csv.writer(buf)
        max_col = 0
        grid: list[dict[int, Any]] = []
        for row in rd["rows"]:
            rmap: dict[int, Any] = {}
            for ref, val in row["cells"].items():
                m = _CELL_REF_RE.match(ref.upper())
                if m:
                    cidx = _col_to_index(m.group(1))
                    rmap[cidx] = val
                    max_col = max(max_col, cidx)
            grid.append(rmap)
        for rmap in grid:
            writer.writerow([rmap.get(i, "") for i in range(1, max_col + 1)])
        raw = buf.getvalue().encode("utf-8")
        _atomic_write_bytes(out_csv, raw)
        return {"ok": True, "output": str(out_csv), "rows": len(grid), "bytes": len(raw)}


# ---------------------------------------------------------------------------
# ORGAN 2: WORD / OPENXML HEADLESS ENGINE (Linux + Windows, 100% stdlib)
# ---------------------------------------------------------------------------

class WordOpenXmlOrgan:
    """Real OpenXML .docx inspector, creator, and formatting-safe text replacer."""

    @staticmethod
    def create(path: Path, paragraphs: list[str]) -> dict[str, Any]:
        ET.register_namespace("w", _WORD_NS)
        ct = ET.Element("Types", xmlns=_CT_NS)
        ET.SubElement(ct, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
        ET.SubElement(ct, "Default", Extension="xml", ContentType="application/xml")
        ET.SubElement(
            ct,
            "Override",
            PartName="/word/document.xml",
            ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        )
        rels = ET.Element("Relationships", xmlns=_PKG_REL_NS)
        ET.SubElement(
            rels,
            "Relationship",
            Id="rId1",
            Type=f"{_REL_NS}/officeDocument",
            Target="word/document.xml",
        )
        doc = ET.Element(f"{{{_WORD_NS}}}document")
        body = ET.SubElement(doc, f"{{{_WORD_NS}}}body")
        for text in paragraphs:
            p = ET.SubElement(body, f"{{{_WORD_NS}}}p")
            r = ET.SubElement(p, f"{{{_WORD_NS}}}r")
            t = ET.SubElement(r, f"{{{_WORD_NS}}}t", {_XML_SPACE: "preserve"})
            t.text = str(text)
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, tree in (
                ("[Content_Types].xml", ct),
                ("_rels/.rels", rels),
                ("word/document.xml", doc),
            ):
                zf.writestr(name, ET.tostring(tree, encoding="utf-8", xml_declaration=True))
        raw = out.getvalue()
        _atomic_write_bytes(path, raw)
        return {"ok": True, "path": str(path), "paragraphs": len(paragraphs), "bytes": len(raw), "blake2s": _blake2s_bytes(raw)}

    @staticmethod
    def inspect(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        try:
            with zipfile.ZipFile(path, "r") as zf:
                if "word/document.xml" not in zf.namelist():
                    return {"ok": False, "error": "missing_word_document_xml"}
                root = ET.fromstring(zf.read("word/document.xml"))
                paras = [
                    "".join(t.text or "" for t in p.iter(f"{{{_WORD_NS}}}t"))
                    for p in root.findall(f".//{{{_WORD_NS}}}p")
                ]
                tables = len(root.findall(f".//{{{_WORD_NS}}}tbl"))
        except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
            return {"ok": False, "error": f"invalid_docx:{exc}"}
        words = sum(len(p.split()) for p in paras)
        return {
            "ok": True,
            "organ": "word",
            "path": str(path),
            "paragraph_count": len(paras),
            "table_count": tables,
            "word_count": words,
            "paragraphs": paras[:64],
            "invariants_ok": len(paras) > 0,
        }

    @classmethod
    def replace_text(cls, path: Path, replacements: dict[str, str]) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        if not isinstance(replacements, dict) or not replacements:
            return {"ok": False, "error": "empty_replacements"}
        ET.register_namespace("w", _WORD_NS)
        hits = 0
        with zipfile.ZipFile(path, "r") as zin:
            if "word/document.xml" not in zin.namelist():
                return {"ok": False, "error": "missing_word_document_xml"}
            root = ET.fromstring(zin.read("word/document.xml"))
            for p in root.findall(f".//{{{_WORD_NS}}}p"):
                t_els = list(p.iter(f"{{{_WORD_NS}}}t"))
                if not t_els:
                    continue
                joined = "".join(t.text or "" for t in t_els)
                updated = joined
                for old, new in replacements.items():
                    if old and old in updated:
                        cnt = updated.count(old)
                        updated = updated.replace(old, str(new))
                        hits += cnt
                if updated != joined:
                    t_els[0].text = updated
                    t_els[0].attrib[_XML_SPACE] = "preserve"
                    for extra in t_els[1:]:
                        extra.text = ""
            new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            out_buf = io.BytesIO()
            with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    if info.filename == "word/document.xml":
                        zout.writestr(info.filename, new_xml)
                    else:
                        zout.writestr(info, zin.read(info.filename))
        _atomic_write_bytes(path, out_buf.getvalue())
        audit = cls.inspect(path)
        return {"ok": bool(audit.get("ok")), "replacements_applied": hits, "audit": audit}


# ---------------------------------------------------------------------------
# ORGAN 3: AUTOCAD HEADLESS (accoreconsole.exe) & PURE-PYTHON DXF BOQ ENGINE
# ---------------------------------------------------------------------------

class AutoCadOrgan:
    """Closed-source AutoCAD accoreconsole.exe headless wrapper + cross-platform DXF BOQ engine."""

    _UNSAFE_SCRIPT_RE = re.compile(r"(?i)\b(shell|sh|startapp|vl-file-delete)\b")

    @staticmethod
    def find_accoreconsole() -> str | None:
        env_p = os.environ.get("CHIMERA_ACCORE_PATH", "").strip()
        if env_p and Path(env_p).is_file():
            return env_p
        w = shutil.which("accoreconsole.exe") or shutil.which("accoreconsole")
        if w:
            return w
        if os.name == "nt":
            ad = Path("C:/Program Files/Autodesk")
            if ad.is_dir():
                found = sorted(ad.glob("AutoCAD*/accoreconsole.exe"), reverse=True)
                if found:
                    return str(found[0])
        return None

    @classmethod
    def probe(cls) -> dict[str, Any]:
        accore = cls.find_accoreconsole()
        ver = ""
        if accore:
            m = re.search(r"AutoCAD\s+(\d{4})", accore, re.I)
            ver = f"AutoCAD {m.group(1)}" if m else Path(accore).parent.name
        vip_focused = False
        fg_exe = ""
        try:
            from .nvcuda_ptx import NvCudaPtxEngine

            vip_focused, fg_exe = NvCudaPtxEngine.is_vip_gpu_focused()
        except Exception:
            pass
        return {
            "ok": True,
            "organ": "autocad",
            "accoreconsole_available": bool(accore),
            "accoreconsole_path": accore or "",
            "autocad_version": ver,
            "dxf_native_available": True,
            "vip_focused": vip_focused,
            "foreground_exe": fg_exe,
            "host_os": platform.system().lower(),
        }

    @staticmethod
    def _parse_dxf_pairs(text: str) -> list[tuple[int, str]]:
        lines = text.splitlines()
        pairs: list[tuple[int, str]] = []
        i = 0
        n = len(lines)
        while i + 1 < n:
            try:
                code = int(lines[i].strip())
            except ValueError:
                i += 1
                continue
            pairs.append((code, lines[i + 1].strip()))
            i += 2
        return pairs

    @classmethod
    def dxf_inspect(cls, path: Path) -> dict[str, Any]:
        """Real ASCII DXF parser computing layers, entity counts, and geometric BOQ lengths/areas."""
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        text = path.read_text(encoding="utf-8", errors="replace")
        pairs = cls._parse_dxf_pairs(text)
        has_eof = any(c == 0 and v.upper() == "EOF" for c, v in pairs)
        if not pairs:
            return {"ok": False, "error": "invalid_empty_dxf"}

        in_entities = False
        in_layer_table = False
        defined_layers: set[str] = set()
        entities: list[dict[str, Any]] = []
        cur: dict[str, Any] | None = None

        def _flush() -> None:
            nonlocal cur
            if cur is not None:
                entities.append(cur)
                cur = None

        i = 0
        while i < len(pairs):
            code, val = pairs[i]
            if code == 0 and val.upper() == "SECTION":
                if i + 1 < len(pairs) and pairs[i + 1][0] == 2:
                    sec = pairs[i + 1][1].upper()
                    in_entities = sec == "ENTITIES"
                    in_layer_table = sec == "TABLES"
                    i += 2
                    continue
            elif code == 0 and val.upper() == "ENDSEC":
                _flush()
                in_entities = False
                in_layer_table = False
            elif in_layer_table and code == 0 and val.upper() == "LAYER":
                j = i + 1
                while j < len(pairs) and pairs[j][0] != 0:
                    if pairs[j][0] == 2 and pairs[j][1]:
                        defined_layers.add(pairs[j][1])
                    j += 1
                i = j
                continue
            elif in_entities:
                if code == 0:
                    _flush()
                    cur = {"type": val.upper(), "layer": "0", "pts": [], "x1": None, "y1": None, "x2": None, "y2": None, "r": None, "closed": False, "text": "", "block": ""}
                elif cur is not None:
                    if code == 8:
                        cur["layer"] = val or "0"
                    elif code == 10:
                        try:
                            fx = float(val)
                            if cur["type"] == "LWPOLYLINE":
                                cur["pts"].append([fx, 0.0])
                            else:
                                cur["x1"] = fx
                        except ValueError:
                            pass
                    elif code == 20:
                        try:
                            fy = float(val)
                            if cur["type"] == "LWPOLYLINE" and cur["pts"]:
                                cur["pts"][-1][1] = fy
                            else:
                                cur["y1"] = fy
                        except ValueError:
                            pass
                    elif code == 11:
                        try:
                            cur["x2"] = float(val)
                        except ValueError:
                            pass
                    elif code == 21:
                        try:
                            cur["y2"] = float(val)
                        except ValueError:
                            pass
                    elif code == 40:
                        try:
                            cur["r"] = float(val)
                        except ValueError:
                            pass
                    elif code == 70 and cur["type"] == "LWPOLYLINE":
                        try:
                            cur["closed"] = bool(int(val) & 1)
                        except ValueError:
                            pass
                    elif code == 1:
                        cur["text"] = val
                    elif code == 2 and cur["type"] == "INSERT":
                        cur["block"] = val
            i += 1
        _flush()

        by_type: dict[str, int] = {}
        by_layer: dict[str, dict[str, Any]] = {}
        xs: list[float] = []
        ys: list[float] = []

        for ent in entities:
            et = ent["type"]
            ly = ent["layer"]
            by_type[et] = by_type.get(et, 0) + 1
            ls = by_layer.setdefault(ly, {"entities": 0, "length": 0.0, "area": 0.0, "blocks": 0, "texts": 0})
            ls["entities"] += 1
            if et == "LINE" and None not in (ent["x1"], ent["y1"], ent["x2"], ent["y2"]):
                ls["length"] += math.hypot(ent["x2"] - ent["x1"], ent["y2"] - ent["y1"])
                xs.extend([ent["x1"], ent["x2"]])
                ys.extend([ent["y1"], ent["y2"]])
            elif et == "LWPOLYLINE" and len(ent["pts"]) >= 2:
                pts = ent["pts"]
                for k in range(len(pts) - 1):
                    ls["length"] += math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
                if ent["closed"]:
                    ls["length"] += math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1])
                xs.extend(p[0] for p in pts)
                ys.extend(p[1] for p in pts)
            elif et == "CIRCLE" and ent["r"] is not None:
                r = abs(float(ent["r"]))
                ls["length"] += 2.0 * math.pi * r
                ls["area"] += math.pi * r * r
                if ent["x1"] is not None and ent["y1"] is not None:
                    xs.extend([ent["x1"] - r, ent["x1"] + r])
                    ys.extend([ent["y1"] - r, ent["y1"] + r])
            elif et == "INSERT":
                ls["blocks"] += 1
            elif et in ("TEXT", "MTEXT"):
                ls["texts"] += 1

        for ly, ls in by_layer.items():
            ls["length"] = round(ls["length"], 4)
            ls["area"] = round(ls["area"], 4)

        all_layers = sorted(defined_layers | set(by_layer.keys()))
        bbox = (
            {"min_x": round(min(xs), 4), "min_y": round(min(ys), 4), "max_x": round(max(xs), 4), "max_y": round(max(ys), 4)}
            if xs and ys
            else None
        )
        return {
            "ok": True,
            "organ": "autocad",
            "path": str(path),
            "entity_count": len(entities),
            "entity_types": by_type,
            "layers": all_layers,
            "boq_by_layer": by_layer,
            "bbox": bbox,
            "has_eof": has_eof,
            "invariants_ok": has_eof and len(entities) >= 0,
        }

    @classmethod
    def dxf_normalize_layers(cls, path: Path, layer_map: dict[str, str]) -> dict[str, Any]:
        if not path.is_file():
            return {"ok": False, "error": f"file_not_found:{path}"}
        if not isinstance(layer_map, dict) or not layer_map:
            return {"ok": False, "error": "empty_layer_map"}
        before = cls.dxf_inspect(path)
        if not before.get("ok"):
            return before
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        renamed = 0
        i = 0
        in_layer = False
        while i + 1 < len(lines):
            code_s = lines[i].strip()
            val_s = lines[i + 1].strip()
            if code_s == "0":
                in_layer = val_s.upper() == "LAYER"
            elif code_s == "8" and val_s in layer_map:
                lines[i + 1] = str(layer_map[val_s])
                renamed += 1
            elif in_layer and code_s == "2" and val_s in layer_map:
                lines[i + 1] = str(layer_map[val_s])
                renamed += 1
            i += 2
        _atomic_write_bytes(path, ("\n".join(lines) + "\n").encode("utf-8"))
        after = cls.dxf_inspect(path)
        invariants_ok = bool(after.get("ok") and after.get("has_eof") and after.get("entity_count") == before.get("entity_count"))
        return {
            "ok": invariants_ok,
            "renamed_occurrences": renamed,
            "entity_count_preserved": after.get("entity_count") == before.get("entity_count"),
            "audit": after,
        }

    @classmethod
    def dxf_boq_to_xlsx(cls, dxf_path: Path, out_xlsx: Path) -> dict[str, Any]:
        info = cls.dxf_inspect(dxf_path)
        if not info.get("ok"):
            return info
        rows: list[list[Any]] = [["Layer", "Entities", "Total Length", "Circle Area", "Blocks", "Texts"]]
        for ly in sorted(info["boq_by_layer"]):
            st = info["boq_by_layer"][ly]
            rows.append([ly, st["entities"], st["length"], st["area"], st["blocks"], st["texts"]])
        res = ExcelOpenXmlOrgan.create(out_xlsx, rows)
        return {
            "ok": bool(res.get("ok")),
            "source_dxf": str(dxf_path),
            "output_xlsx": str(out_xlsx),
            "layers_exported": len(rows) - 1,
            "total_entities": info["entity_count"],
            "xlsx": res,
        }

    @classmethod
    def accore_script(
        cls,
        drawing_path: Path,
        script_lines: list[str],
        *,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        accore = cls.find_accoreconsole()
        if not accore:
            return {"ok": False, "error": "accoreconsole_not_installed", "needs_remote_organ": "autocad"}
        if not drawing_path.is_file():
            return {"ok": False, "error": f"file_not_found:{drawing_path}"}
        if drawing_path.suffix.lower() in (".ac$", ".bak"):
            return {"ok": False, "error": "refused_temp_autocad_file"}
        script_text = "\n".join(str(ln) for ln in script_lines) + "\n"
        if cls._UNSAFE_SCRIPT_RE.search(script_text):
            return {"ok": False, "error": "unsafe_autocad_script_command_vetoed"}

        def console_tail(raw: bytes) -> str:
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                codec = "utf-16"
            elif b"\x00" in raw[:64]:
                codec = "utf-16-le"
            else:
                import locale

                codec = locale.getpreferredencoding(False)
            return raw.decode(codec, errors="replace")[-2000:]

        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="chimera-accore-") as td:
            scr = Path(td) / "chimera_run.scr"
            scr.write_text(script_text, encoding="utf-8")
            from .gpu_reservation import reserve_workstation_gpu

            with reserve_workstation_gpu() as gpu_reserved:
                proc = subprocess.run(
                    [accore, "/i", str(drawing_path), "/s", str(scr), "/l", "en-US"],
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=max(5.0, min(120.0, float(timeout_s))),
                    creationflags=_NO_WINDOW,
                )
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "gpu_reserved": gpu_reserved,
            "accoreconsole": accore,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "stdout_tail": console_tail(proc.stdout),
            "stderr_tail": console_tail(proc.stderr)[-800:],
        }


# ---------------------------------------------------------------------------
# CRYPTOGRAPHIC SESSION UNDO + MULTIVERSE RACE + PASSIVE ASSIMILATOR + MESH
# ---------------------------------------------------------------------------

class UniversalAppHarnessEngine:
    """Unified stateful CLI-Anything++ App-Organ engine with cryptographic Ctrl+Z and Mesh Relay."""

    MAX_UNDO_PER_SESSION = 64

    def __init__(
        self,
        root: Path,
        *,
        repeller_sink: Callable[[str, str, dict[str, Any]], Any] | None = None,
        kioxia_index_sink: Callable[[list[dict[str, Any]]], Any] | None = None,
        mycelium_ref: Any = None,
    ) -> None:
        self.root = Path(root)
        self.cas_dir = self.root / "undo_cas"
        self.macros_dir = self.root / "macros"
        self.registry_path = self.root / "organ_registry.json"
        self.sessions_path = self.root / "sessions.json"
        self._repeller_sink = repeller_sink
        self._kioxia_index_sink = kioxia_index_sink
        self._mycelium = mycelium_ref
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = self._load_sessions()
        self._registry: dict[str, Any] = self._load_registry()

    def _load_sessions(self) -> dict[str, dict[str, Any]]:
        if self.sessions_path.is_file():
            try:
                raw = json.loads(self.sessions_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
            except (OSError, ValueError):
                pass
        return {}

    def _save_sessions_locked(self) -> None:
        try:
            _atomic_write_json(self.sessions_path, self._sessions)
        except OSError:
            pass

    def _load_registry(self) -> dict[str, Any]:
        if self.registry_path.is_file():
            try:
                raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("organs"), dict):
                    return raw
            except (OSError, ValueError):
                pass
        return {"schema": "chimera.app_harness.registry.v1", "organs": {}, "discovered_at": 0.0}

    def _cas_put(self, data: bytes) -> str:
        dg = _blake2s_bytes(data)
        self.cas_dir.mkdir(parents=True, exist_ok=True)
        dst = self.cas_dir / dg
        if not dst.exists():
            _atomic_write_bytes(dst, data)
        return dg

    def _cas_get(self, dg: str) -> bytes | None:
        p = self.cas_dir / str(dg or "")
        return p.read_bytes() if p.is_file() else None

    def _mint_repeller(self, tag: str, summary: str, meta: dict[str, Any]) -> bool:
        if self._repeller_sink is None:
            return False
        try:
            res = self._repeller_sink(tag, summary, meta)
            return bool((res or {}).get("ok"))
        except Exception:
            return False

    # --- 1. Zero-Bloat Organ Discovery & Kioxia Cartridge Indexing ---

    def discover_organs(self, *, index_kioxia: bool = False) -> dict[str, Any]:
        ac = AutoCadOrgan.probe()
        organs: dict[str, dict[str, Any]] = {
            "excel": {
                "kind": "openxml_native",
                "available": True,
                "headless": True,
                "actions": ["create", "inspect", "read_sheet", "set_cells", "export_csv"],
                "extensions": [".xlsx"],
            },
            "word": {
                "kind": "openxml_native",
                "available": True,
                "headless": True,
                "actions": ["create", "inspect", "replace_text"],
                "extensions": [".docx"],
            },
            "autocad": {
                "kind": "closed_source_headless_plus_dxf",
                "available": True,
                "headless": True,
                "accoreconsole_available": ac["accoreconsole_available"],
                "binary": ac["accoreconsole_path"],
                "version": ac["autocad_version"],
                "actions": ["probe", "dxf_inspect", "dxf_normalize_layers", "dxf_boq_to_xlsx", "accore_script"],
                "extensions": [".dxf", ".dwg"],
            },
        }
        ext_bins = {
            "libreoffice": ["soffice", "libreoffice"],
            "ffmpeg": ["ffmpeg"],
            "blender": ["blender"],
            "freecad": ["freecadcmd", "freecad"],
            "gimp": ["gimp-console", "gimp"],
            "pdf_tools": ["pdftoppm", "gs"],
            "git": ["git"],
            "docker": ["docker"],
        }
        for name, cands in ext_bins.items():
            found = next((shutil.which(c) for c in cands if shutil.which(c)), None)
            organs[name] = {
                "kind": "system_cli_organ",
                "available": bool(found),
                "headless": True,
                "binary": found or "",
                "actions": ["probe"],
            }

        reg = {
            "schema": "chimera.app_harness.registry.v1",
            "host": platform.node(),
            "os": platform.system().lower(),
            "discovered_at": round(time.time(), 1),
            "organs": organs,
        }
        with self._lock:
            self._registry = reg
            try:
                _atomic_write_json(self.registry_path, reg)
            except OSError:
                pass

        indexed = 0
        if index_kioxia and self._kioxia_index_sink is not None:
            items = [
                {
                    "item_id": f"harness:{platform.node()}:{k}",
                    "domain": "app_harness",
                    "text": f"app_organ={k} kind={v['kind']} available={v['available']} actions={','.join(v.get('actions', []))} binary={v.get('binary', '')}",
                }
                for k, v in organs.items()
            ]
            try:
                res_idx = self._kioxia_index_sink(items)
                indexed = int((res_idx or {}).get("written", len(items)))
            except Exception:
                indexed = 0

        return {
            "ok": True,
            "host": reg["host"],
            "os": reg["os"],
            "available_count": sum(1 for v in organs.values() if v.get("available")),
            "total_organs": len(organs),
            "kioxia_indexed": indexed,
            "organs": organs,
        }

    # --- 2. Core Action Executor with Cryptographic Transaction + Auto-Rollback ---

    def _run_organ_raw(self, organ: str, action: str, params: dict[str, Any]) -> tuple[dict[str, Any], Path | None]:
        org = str(organ or "").strip().lower()
        act = str(action or "").strip().lower()
        target = Path(str(params["path"])) if params.get("path") else None

        if org == "excel":
            if act == "create" and target:
                return ExcelOpenXmlOrgan.create(target, list(params.get("rows") or [])), target
            if act == "inspect" and target:
                return ExcelOpenXmlOrgan.inspect(target), None
            if act == "read_sheet" and target:
                return ExcelOpenXmlOrgan.read_sheet(target, sheet=params.get("sheet", 0), max_rows=int(params.get("max_rows") or 200)), None
            if act == "set_cells" and target:
                return ExcelOpenXmlOrgan.set_cells(target, dict(params.get("updates") or {}), sheet=params.get("sheet", 0)), target
            if act == "export_csv" and target and params.get("output"):
                out_p = Path(str(params["output"]))
                return ExcelOpenXmlOrgan.export_csv(target, out_p, sheet=params.get("sheet", 0)), out_p
            return {"ok": False, "error": f"invalid_excel_action:{act}"}, None

        if org == "word":
            if act == "create" and target:
                return WordOpenXmlOrgan.create(target, list(params.get("paragraphs") or [])), target
            if act == "inspect" and target:
                return WordOpenXmlOrgan.inspect(target), None
            if act == "replace_text" and target:
                return WordOpenXmlOrgan.replace_text(target, dict(params.get("replacements") or {})), target
            return {"ok": False, "error": f"invalid_word_action:{act}"}, None

        if org == "autocad":
            if act == "probe":
                return AutoCadOrgan.probe(), None
            if act == "dxf_inspect" and target:
                return AutoCadOrgan.dxf_inspect(target), None
            if act == "dxf_normalize_layers" and target:
                return AutoCadOrgan.dxf_normalize_layers(target, dict(params.get("layer_map") or {})), target
            if act == "dxf_boq_to_xlsx" and target and params.get("output"):
                out_p = Path(str(params["output"]))
                return AutoCadOrgan.dxf_boq_to_xlsx(target, out_p), out_p
            if act == "accore_script" and target:
                return AutoCadOrgan.accore_script(
                    target,
                    list(params.get("script_lines") or []),
                    timeout_s=float(params.get("timeout_s") or 30.0),
                ), target
            return {"ok": False, "error": f"invalid_autocad_action:{act}"}, None

        return {"ok": False, "error": f"unknown_organ:{org}"}, None

    def _try_remote_mesh_exec(
        self,
        organ: str,
        action: str,
        params: dict[str, Any],
        *,
        timeout_s: float = 25.0,
    ) -> dict[str, Any] | None:
        mm = self._mycelium
        if mm is None or getattr(mm, "mode", "island") != "federated":
            return None
        peers = mm.list_peers() if hasattr(mm, "list_peers") else []
        headers = {"Content-Type": "application/json"}
        if hasattr(mm, "_auth_headers"):
            headers.update(mm._auth_headers())

        wire_params = dict(params)
        target_path = Path(str(params["path"])) if params.get("path") else None
        if target_path and target_path.is_file():
            raw = target_path.read_bytes()
            wire_params["input_b64"] = base64.b64encode(raw).decode("ascii")
            wire_params["input_name"] = target_path.name
            wire_params["input_blake2s"] = _blake2s_bytes(raw)
            wire_params.pop("path", None)

        payload = json.dumps({"organ": organ, "action": action, "params": wire_params}).encode("utf-8")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for peer in peers:
            for ep in peer.get("endpoints") or []:
                try:
                    req = urllib.request.Request(f"{ep}/v1/harness/remote-exec", data=payload, headers=headers, method="POST")
                    with opener.open(req, timeout=timeout_s) as r:
                        res = json.loads(r.read().decode("utf-8"))
                    if res.get("ok"):
                        if target_path and isinstance(res.get("output_b64"), str):
                            out_bytes = base64.b64decode(res.pop("output_b64"))
                            if res.get("output_blake2s") and _blake2s_bytes(out_bytes) != res["output_blake2s"]:
                                return {"ok": False, "error": "remote_output_blake2s_mismatch"}
                            _atomic_write_bytes(target_path, out_bytes)
                        res["executed_on_peer"] = peer.get("name", ep)
                        return res
                except Exception:
                    continue
        return None

    def execute(
        self,
        organ: str,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str = "default",
        allow_remote: bool = False,
    ) -> dict[str, Any]:
        p = dict(params or {})
        sid = str(session_id or "default")[:48]
        mutating = (str(organ).lower(), str(action).lower()) in {
            ("excel", "create"),
            ("excel", "set_cells"),
            ("excel", "export_csv"),
            ("word", "create"),
            ("word", "replace_text"),
            ("autocad", "dxf_normalize_layers"),
            ("autocad", "dxf_boq_to_xlsx"),
            ("autocad", "accore_script"),
        }
        target_p = Path(str(p.get("output") or p.get("path"))) if (mutating and (p.get("output") or p.get("path"))) else None
        before_bytes = target_p.read_bytes() if (target_p and target_p.is_file()) else None
        before_dg = self._cas_put(before_bytes) if before_bytes is not None else None

        res, touched = self._run_organ_raw(organ, action, p)

        # Cross-body mesh fallback if local organ lacks closed-source binary (e.g. svhome -> win-desktop AutoCAD)
        if not res.get("ok") and res.get("needs_remote_organ") and allow_remote:
            rem = self._try_remote_mesh_exec(organ, action, p)
            if rem is not None:
                res = rem

        if mutating and target_p is not None:
            if not res.get("ok"):
                # Automatic cryptographic rollback + Negative VSA Repeller vaccination!
                rolled_back = False
                if before_bytes is not None:
                    _atomic_write_bytes(target_p, before_bytes)
                    rolled_back = True
                elif target_p.exists():
                    try:
                        target_p.unlink()
                        rolled_back = True
                    except OSError:
                        pass
                rep_ok = self._mint_repeller(
                    f"harness_fail_{uuid.uuid4().hex[:10]}",
                    f"app_harness failure organ={organ} action={action} error={res.get('error') or 'invariant_failed'}",
                    {"organ": organ, "action": action, "error": str(res.get("error") or "invariant_failed")},
                )
                res["rolled_back"] = rolled_back
                res["repeller_minted"] = rep_ok
                return res

            after_bytes = target_p.read_bytes() if target_p.is_file() else b""
            after_dg = self._cas_put(after_bytes)
            tx = {
                "tx_id": f"tx-{uuid.uuid4().hex[:10]}",
                "ts": round(time.time(), 2),
                "organ": organ,
                "action": action,
                "path": str(target_p),
                "before_blake2s": before_dg,
                "after_blake2s": after_dg,
            }
            with self._lock:
                sess = self._sessions.setdefault(sid, {"undo": [], "redo": []})
                sess["undo"].append(tx)
                if len(sess["undo"]) > self.MAX_UNDO_PER_SESSION:
                    sess["undo"] = sess["undo"][-self.MAX_UNDO_PER_SESSION:]
                sess["redo"].clear()
                self._save_sessions_locked()
            res["tx"] = tx
            res["session_id"] = sid
        return res

    def remote_exec(self, organ: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """Execute an authenticated peer's organ request inside a clean temp sandbox."""
        p = dict(params or {})
        in_b64 = p.pop("input_b64", None)
        in_name = Path(str(p.pop("input_name", "input.bin"))).name
        expected_dg = p.pop("input_blake2s", None)
        with tempfile.TemporaryDirectory(prefix="chimera-remote-organ-") as td:
            if isinstance(in_b64, str):
                raw = base64.b64decode(in_b64)
                if expected_dg and _blake2s_bytes(raw) != expected_dg:
                    return {"ok": False, "error": "input_blake2s_mismatch"}
                in_path = Path(td) / in_name
                in_path.write_bytes(raw)
                p["path"] = str(in_path)
            res = self.execute(organ, action, p, session_id="remote_peer", allow_remote=False)
            if res.get("ok") and p.get("path") and Path(p["path"]).is_file():
                out_raw = Path(p["path"]).read_bytes()
                res["output_b64"] = base64.b64encode(out_raw).decode("ascii")
                res["output_blake2s"] = _blake2s_bytes(out_raw)
            return res

    def undo(self, session_id: str = "default") -> dict[str, Any]:
        sid = str(session_id or "default")
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess or not sess.get("undo"):
                return {"ok": False, "error": "nothing_to_undo", "session_id": sid}
            tx = sess["undo"].pop()
            target = Path(tx["path"])
            if tx["before_blake2s"] is None:
                if target.exists():
                    target.unlink()
            else:
                raw = self._cas_get(tx["before_blake2s"])
                if raw is None:
                    return {"ok": False, "error": "undo_cas_blob_missing"}
                _atomic_write_bytes(target, raw)
            sess["redo"].append(tx)
            self._save_sessions_locked()
            return {"ok": True, "undone": tx, "remaining_undo": len(sess["undo"]), "redo_depth": len(sess["redo"])}

    def redo(self, session_id: str = "default") -> dict[str, Any]:
        sid = str(session_id or "default")
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess or not sess.get("redo"):
                return {"ok": False, "error": "nothing_to_redo", "session_id": sid}
            tx = sess["redo"].pop()
            raw = self._cas_get(tx["after_blake2s"])
            if raw is None:
                return {"ok": False, "error": "redo_cas_blob_missing"}
            _atomic_write_bytes(Path(tx["path"]), raw)
            sess["undo"].append(tx)
            self._save_sessions_locked()
            return {"ok": True, "redone": tx, "undo_depth": len(sess["undo"]), "remaining_redo": len(sess["redo"])}

    def history(self, session_id: str = "default") -> dict[str, Any]:
        sid = str(session_id or "default")
        with self._lock:
            sess = self._sessions.get(sid) or {"undo": [], "redo": []}
            return {"ok": True, "session_id": sid, "undo": list(sess["undo"]), "redo": list(sess["redo"])}

    # --- 3. Multiverse Speculative Dry-Run Race ---

    def dry_run_race(
        self,
        organ: str,
        target_path: Path,
        candidates: list[dict[str, Any]],
        *,
        commit_winner: bool = True,
        session_id: str = "default",
    ) -> dict[str, Any]:
        if not target_path.is_file():
            return {"ok": False, "error": f"file_not_found:{target_path}"}
        if not isinstance(candidates, list) or not candidates:
            return {"ok": False, "error": "empty_candidates"}

        orig_bytes = target_path.read_bytes()
        orig_dg = _blake2s_bytes(orig_bytes)
        scored: list[dict[str, Any]] = []
        winner_bytes: bytes | None = None
        winner_label = ""

        with tempfile.TemporaryDirectory(prefix="chimera-multiverse-app-") as td:
            for idx, cand in enumerate(candidates[:8]):
                label = str(cand.get("label") or f"branch_{idx}")
                steps = list(cand.get("steps") or [])
                branch_file = Path(td) / f"b{idx}{target_path.suffix}"
                branch_file.write_bytes(orig_bytes)
                t0 = time.perf_counter()
                all_ok = True
                step_results: list[dict[str, Any]] = []
                for step in steps:
                    sp = dict(step.get("params") or {})
                    sp["path"] = str(branch_file)
                    sr, _ = self._run_organ_raw(organ, str(step.get("action") or ""), sp)
                    step_results.append(sr)
                    if not sr.get("ok"):
                        all_ok = False
                        break
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                b_bytes = branch_file.read_bytes()
                changed = b_bytes != orig_bytes
                score = (100 if all_ok else 0) + (10 if changed else 0) - min(9.0, ms / 1000.0)
                rec = {
                    "label": label,
                    "ok": all_ok,
                    "changed": changed,
                    "score": round(score, 3),
                    "elapsed_ms": ms,
                    "blake2s": _blake2s_bytes(b_bytes),
                    "steps_run": len(step_results),
                }
                scored.append(rec)
                if all_ok and (winner_bytes is None or score > max(x["score"] for x in scored[:-1] if x["ok"])):
                    winner_bytes = b_bytes
                    winner_label = label

        committed = False
        tx = None
        if commit_winner and winner_bytes is not None:
            before_dg = self._cas_put(orig_bytes)
            after_dg = self._cas_put(winner_bytes)
            _atomic_write_bytes(target_path, winner_bytes)
            tx = {
                "tx_id": f"race-{uuid.uuid4().hex[:10]}",
                "ts": round(time.time(), 2),
                "organ": organ,
                "action": f"multiverse_commit:{winner_label}",
                "path": str(target_path),
                "before_blake2s": before_dg,
                "after_blake2s": after_dg,
            }
            with self._lock:
                sess = self._sessions.setdefault(session_id, {"undo": [], "redo": []})
                sess["undo"].append(tx)
                sess["redo"].clear()
                self._save_sessions_locked()
            committed = True

        return {
            "ok": winner_bytes is not None,
            "organ": organ,
            "target": str(target_path),
            "before_blake2s": orig_dg,
            "winner": winner_label or None,
            "committed": committed,
            "tx": tx,
            "branches": scored,
        }

    # --- 4. Passive Workflow Assimilator (Before/After File Diff -> Macro Spore) ---

    def assimilate_diff(self, name: str, before_path: Path, after_path: Path) -> dict[str, Any]:
        clean = "".join(ch for ch in str(name or "macro") if ch.isalnum() or ch in "._-")[:64] or "macro"
        if not before_path.is_file() or not after_path.is_file():
            return {"ok": False, "error": "missing_before_or_after_file"}
        ext = before_path.suffix.lower()
        macro: dict[str, Any] = {"schema": "chimera.macro_spore.v1", "name": clean, "created_at": round(time.time(), 1)}

        if ext == ".xlsx":
            b_rd = ExcelOpenXmlOrgan.read_sheet(before_path)
            a_rd = ExcelOpenXmlOrgan.read_sheet(after_path)
            if not (b_rd.get("ok") and a_rd.get("ok")):
                return {"ok": False, "error": "xlsx_diff_parse_failed"}
            delta = {k: v for k, v in a_rd["cells"].items() if b_rd["cells"].get(k) != v}
            macro.update({"organ": "excel", "action": "set_cells", "params": {"updates": delta}})
        elif ext == ".docx":
            b_in = WordOpenXmlOrgan.inspect(before_path)
            a_in = WordOpenXmlOrgan.inspect(after_path)
            if not (b_in.get("ok") and a_in.get("ok")):
                return {"ok": False, "error": "docx_diff_parse_failed"}
            reps = {bp: ap for bp, ap in zip(b_in["paragraphs"], a_in["paragraphs"]) if bp != ap and bp}
            macro.update({"organ": "word", "action": "replace_text", "params": {"replacements": reps}})
        elif ext == ".dxf":
            b_in = AutoCadOrgan.dxf_inspect(before_path)
            a_in = AutoCadOrgan.dxf_inspect(after_path)
            if not (b_in.get("ok") and a_in.get("ok")):
                return {"ok": False, "error": "dxf_diff_parse_failed"}
            removed = [ly for ly in b_in["layers"] if ly not in a_in["layers"]]
            added = [ly for ly in a_in["layers"] if ly not in b_in["layers"]]
            lmap = {o: n for o, n in zip(removed, added)}
            macro.update({"organ": "autocad", "action": "dxf_normalize_layers", "params": {"layer_map": lmap}})
        else:
            return {"ok": False, "error": f"unsupported_assimilate_ext:{ext}"}

        self.macros_dir.mkdir(parents=True, exist_ok=True)
        mpath = self.macros_dir / f"{clean}.json"
        _atomic_write_json(mpath, macro)
        return {"ok": True, "macro_path": str(mpath), "macro": macro}

    def list_macros(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        if self.macros_dir.is_dir():
            for p in sorted(self.macros_dir.glob("*.json")):
                try:
                    items.append(json.loads(p.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return {"ok": True, "count": len(items), "macros": items}

    def replay_macro(self, name: str, target_paths: list[str], *, session_id: str = "default") -> dict[str, Any]:
        clean = "".join(ch for ch in str(name or "") if ch.isalnum() or ch in "._-")[:64]
        mpath = self.macros_dir / f"{clean}.json"
        if not mpath.is_file():
            return {"ok": False, "error": f"macro_not_found:{clean}"}
        macro = json.loads(mpath.read_text(encoding="utf-8"))
        results: list[dict[str, Any]] = []
        for tp in target_paths:
            p = dict(macro.get("params") or {})
            p["path"] = str(tp)
            results.append(self.execute(macro["organ"], macro["action"], p, session_id=session_id))
        return {
            "ok": all(r.get("ok") for r in results) and bool(results),
            "macro": clean,
            "processed": len(results),
            "results": results,
        }

    def status(self) -> dict[str, Any]:
        if not self._registry.get("organs"):
            self.discover_organs(index_kioxia=False)
        with self._lock:
            sess_summary = {k: {"undo": len(v.get("undo", [])), "redo": len(v.get("redo", []))} for k, v in self._sessions.items()}
            reg = dict(self._registry)
        return {
            "ok": True,
            "schema": "chimera.app_harness.v1",
            "host": platform.node(),
            "os": platform.system().lower(),
            "available_organs": [k for k, v in (reg.get("organs") or {}).items() if v.get("available")],
            "organs": reg.get("organs") or {},
            "sessions": sess_summary,
            "macros_count": len(list(self.macros_dir.glob("*.json"))) if self.macros_dir.is_dir() else 0,
        }

    def dispatch(self, action: str, **kwargs: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status()
        if act == "discover":
            return self.discover_organs(index_kioxia=bool(kwargs.get("index_kioxia", False)))
        if act == "exec":
            return self.execute(
                str(kwargs.get("organ") or ""),
                str(kwargs.get("organ_action") or kwargs.get("cmd") or ""),
                dict(kwargs.get("params") or {}),
                session_id=str(kwargs.get("session_id") or "default"),
                allow_remote=bool(kwargs.get("allow_remote", False)),
            )
        if act == "remote_exec":
            return self.remote_exec(
                str(kwargs.get("organ") or ""),
                str(kwargs.get("organ_action") or kwargs.get("cmd") or ""),
                dict(kwargs.get("params") or {}),
            )
        if act == "undo":
            return self.undo(str(kwargs.get("session_id") or "default"))
        if act == "redo":
            return self.redo(str(kwargs.get("session_id") or "default"))
        if act == "history":
            return self.history(str(kwargs.get("session_id") or "default"))
        if act == "race":
            return self.dry_run_race(
                str(kwargs.get("organ") or ""),
                Path(str(kwargs.get("path") or "")),
                list(kwargs.get("candidates") or []),
                commit_winner=bool(kwargs.get("commit_winner", True)),
                session_id=str(kwargs.get("session_id") or "default"),
            )
        if act == "assimilate":
            return self.assimilate_diff(
                str(kwargs.get("name") or "macro"),
                Path(str(kwargs.get("before_path") or "")),
                Path(str(kwargs.get("after_path") or "")),
            )
        if act == "macros":
            return self.list_macros()
        if act == "replay":
            return self.replay_macro(
                str(kwargs.get("name") or ""),
                list(kwargs.get("target_paths") or []),
                session_id=str(kwargs.get("session_id") or "default"),
            )
        return {"ok": False, "error": f"unknown_harness_action:{act}"}
