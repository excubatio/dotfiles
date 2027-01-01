#!/usr/bin/env python3
"""Build and audit a public, deceased-only mirror of local genealogy data.

Reads canonical verified GEDCOMs, record evaluations, media, and Ancestry
archives from a source directory, writes a privacy-filtered copy into a target
Git repository, and records all exclusions in an out-of-repo CSV log.

Privacy rules (conservative):
- A person is deceased if the GEDCOM has no RESN privacy flag and any of these
  holds (Y = current year):
  1. a DEAT or BURI record exists (including "1 DEAT Y");
  2. a birth or baptism year is more than 110 years ago (<= Y-110);
  3. a marriage year (on the person or their family) is more than 90 years
     ago (<= Y-90);
  4. a child was born more than 90 years ago (<= Y-90);
  5. the person's own birth is unknown and a parent was born more than 130
     years ago (<= Y-130).
  Exception: someone with a known birth or baptism after 1930 and no death or
  burial record stays living. Everyone else, including people with no dates
  and no qualifying relatives, is treated as living.
- In filtered GEDCOMs, living individuals are retained as obfuscated stubs
  ("Living /Private/") with sex and FAMS/FAMC links preserved so tree structure
  stays intact; all other facts, notes, sources, and media are stripped, and
  non-numeric XREFs are remapped to opaque IDs. Family events (MARR, DIV, etc.)
  are stripped whenever either spouse is living. Media objects or note/citation
  lines referencing living people are dropped or redacted.
- Living people listed in the opt-in allowlist (living-allowlist.csv) are
  published in full instead of as placeholders, and are marked "1 _LIVING Y".
  The allowlist starts empty.
- In records, media, and Ancestry archives, only items belonging exclusively to
  deceased people are included. Records dated 1940 or later from sensitive
  collections (censuses, directories, public records, voter lists, obituaries,
  funeral homes, yearbooks) and any text/media referencing living people or
  sensitive patterns are excluded.

Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

YEAR_RE = re.compile(r"\b(1[0-9]{3}|20[0-2][0-9])\b")
GED_LINE_RE = re.compile(r"^(\d+)\s+(?:(@[^@]+@)\s+)?(\S+)(?:\s+(.*))?$")
NUMERIC_XREF_RE = re.compile(r"^@I\d+@$")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

SENSITIVE_COLLECTION_KEYWORDS = (
    "census",
    "director",
    "phone",
    "public record",
    "voter",
    "election",
    "obituar",
    "funeral home",
    "yearbook",
    "stories and events",
    "address",
)

SENSITIVE_FILENAME_KEYWORDS = (
    "census",
    "director",
    "phone",
    "public_record",
    "public-record",
    "voter",
    "obituar",
    "yearbook",
)

BUILTIN_SENSITIVE_PATTERNS = (
    re.compile(r"\bFOIA\b", re.IGNORECASE),
    re.compile(r"\bGEDmatch\b", re.IGNORECASE),
    re.compile(r"ancestry\.com/dna", re.IGNORECASE),
    re.compile(r"\bDNA\s+kit\b", re.IGNORECASE),
)

TEXT_EXTENSIONS = {".ged", ".md", ".txt", ".csv", ".htm", ".html", ".json", ".yaml", ".yml"}
LFS_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".tif",
    ".tiff",
    ".pdf",
    ".docx",
    ".rtf",
}

MANAGED_SUBDIRS = ("gedcom", "records", "media", "ancestry-archive")


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def extract_min_year(text: str | None) -> int | None:
    if not text:
        return None
    years = [int(y) for y in YEAR_RE.findall(str(text))]
    return min(years) if years else None


def extract_all_years(text: str | None) -> list[int]:
    if not text:
        return []
    return [int(y) for y in YEAR_RE.findall(str(text))]


def clean_gedcom_name(raw_name: str) -> str:
    return re.sub(r"\s+", " ", raw_name.replace("/", " ")).strip()


def name_variants(full_name: str) -> list[str]:
    """Return full name and First Last variant (when distinct and safe)."""
    cleaned = re.sub(r"\([^)]*\)", "", full_name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    out: list[str] = []
    if cleaned and "[" not in cleaned and len(cleaned.split()) >= 2:
        out.append(cleaned)
        tokens = [t.strip(".,") for t in cleaned.split() if t.strip(".,")]
        # Strip trailing generational suffixes for First Last pair
        while len(tokens) > 2 and tokens[-1].lower() in ("jr", "sr", "ii", "iii", "iv"):
            tokens.pop()
        if len(tokens) >= 3 and len(tokens[0]) >= 3 and len(tokens[-1]) >= 3:
            first_last = f"{tokens[0]} {tokens[-1]}"
            if first_last != cleaned:
                out.append(first_last)
    return out


def load_extra_sensitive_terms(path: Path | None) -> list[str]:
    if not path or not path.is_file():
        return []
    terms: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            terms.append(s)
    return terms


def compile_term_patterns(terms: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    for term in sorted(set(terms), key=len, reverse=True):
        if len(term) < 3:
            continue
        escaped = re.escape(term)
        if term[0].isalnum() and term[-1].isalnum():
            pat = re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])", re.IGNORECASE)
        else:
            pat = re.compile(escaped, re.IGNORECASE)
        patterns.append((term, pat))
    return patterns


def check_sensitive_text(
    text: str,
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
) -> str | None:
    if EMAIL_RE.search(text):
        return "contains_email_address"
    for pat in BUILTIN_SENSITIVE_PATTERNS:
        if pat.search(text):
            return f"contains_sensitive_pattern:{pat.pattern}"
    for _term, pat in extra_term_patterns:
        if pat.search(text):
            return "contains_configured_sensitive_term"
    for name, pat in living_name_patterns:
        if pat.search(text):
            return f"mentions_living_person:{name}"
    return None


def redact_text_for_gedcom(
    text: str,
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
) -> tuple[str, bool]:
    changed = False
    out = text
    for _name, pat in living_name_patterns:
        new_out, n = pat.subn("[Private]", out)
        if n:
            out = new_out
            changed = True
    for _term, pat in extra_term_patterns:
        new_out, n = pat.subn("[Private]", out)
        if n:
            out = new_out
            changed = True
    new_out, n = EMAIL_RE.subn("[Private]", out)
    if n:
        out = new_out
        changed = True
    return out, changed


def extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ""
            xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
            return re.sub(r"<[^>]+>", " ", xml)
    except (zipfile.BadZipFile, OSError, KeyError):
        return ""


def parse_gedcom(path: Path) -> list[dict]:
    records: list[dict] = []
    cur: dict | None = None
    with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
        for raw in fh:
            line = raw.rstrip("\r\n")
            m = GED_LINE_RE.match(line)
            if not m:
                continue
            lvl = int(m.group(1))
            xref = m.group(2)
            tag = m.group(3)
            val = m.group(4) or ""
            if lvl == 0:
                cur = {"xref": xref, "tag": tag, "val": val, "lines": [(lvl, xref, tag, val)]}
                records.append(cur)
            elif cur is not None:
                cur["lines"].append((lvl, xref, tag, val))
    return records


ALLOWLIST: set[tuple[str, str]] = set()
ALLOWLIST_NAMES: set[str] = set()
ALLOWLIST_PIDS: dict[str, set[str]] = defaultdict(set)
# Ancestry person ids (numeric) that the verified GEDCOM classifies as deceased.
GED_DECEASED_PIDS: dict[str, set[str]] = defaultdict(set)


def norm_xref(xref: str) -> str:
    return xref.strip().strip("@")


def is_opted_in(side: str, xref: str | None) -> bool:
    return bool(xref) and (side.lower(), norm_xref(xref)) in ALLOWLIST


def load_living_allowlist(path: Path) -> None:
    """Load opt-in living people. Missing file means nobody is opted in."""
    ALLOWLIST.clear()
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != ["tree", "xref", "note"]:
            raise SystemExit(f"Invalid living allowlist header: {path}")
        for row in reader:
            tree = (row.get("tree") or "").strip().lower()
            xref = norm_xref(row.get("xref") or "")
            if not tree and not xref:
                continue
            if tree not in {"buff", "patten"} or not xref:
                raise SystemExit(f"Invalid living allowlist entry in {path}")
            ALLOWLIST.add((tree, xref))


BIRTH_EVENT_TAGS = ("BIRT", "BAPM", "CHR", "CHRA")
LIVING_BIRTH_FLOOR = 1930  # known birth after this year and no death record => living


def classify_gedcom_indi(rec: dict, cutoff_year: int) -> tuple[bool, str, str, int | None, int | None]:
    """Classify one individual from their own record only (legacy own-record rules).

    Kept for callers that have no family context. The living decision for the
    mirror uses classify_gedcom_file, which adds the relative-based rules.
    """
    name = ""
    birth_year: int | None = None
    death_year: int | None = None
    death_found = False
    burial_found = False
    resn_privacy = False
    cur_event: str | None = None

    for lvl, _xref, tag, val in rec["lines"][1:]:
        if lvl == 1:
            cur_event = tag
            if tag == "NAME" and not name:
                name = clean_gedcom_name(val)
            elif tag == "DEAT":
                if val.strip().upper() != "N":
                    death_found = True
            elif tag == "BURI":
                burial_found = True
            elif tag == "RESN" and "priv" in val.lower():
                resn_privacy = True
        elif lvl == 2:
            if cur_event == "BIRT" and tag == "DATE" and birth_year is None:
                birth_year = extract_min_year(val)
            elif cur_event == "DEAT":
                if tag == "DATE":
                    death_year = extract_min_year(val)
                    death_found = True
                elif tag == "PLAC" and val.strip():
                    death_found = True
            elif cur_event == "BURI" and tag in ("DATE", "PLAC") and val.strip():
                burial_found = True

    if resn_privacy:
        return False, "resn_privacy", name, birth_year, death_year
    if death_found or burial_found:
        return True, "death_or_burial", name, birth_year, death_year
    if birth_year is not None and birth_year <= cutoff_year:
        return True, f"born_on_or_before_{cutoff_year}", name, birth_year, death_year
    return False, "no_death_and_not_over_110", name, birth_year, death_year


def _event_years(rec: dict, tags: tuple[str, ...]) -> list[int]:
    """Years on level-2 DATE lines under any level-1 event whose tag is in tags."""
    out: list[int] = []
    cur: str | None = None
    for lvl, _xref, tag, val in rec["lines"][1:]:
        if lvl == 1:
            cur = tag
        elif lvl == 2 and tag == "DATE" and cur in tags:
            out.extend(extract_all_years(val))
    return out


def classify_gedcom_file(
    records: list[dict], current_year: int
) -> dict[str, tuple[bool, str, str, int | None, int | None]]:
    """Classify every INDI in a parsed GEDCOM, using family links to relatives.

    Returns {xref: (is_deceased, reason, name, birth_year, death_year)}.
    See the module docstring for the rules.
    """
    birth_cut = current_year - 110
    marriage_cut = current_year - 90
    parent_cut = current_year - 130

    indis = {r["xref"]: r for r in records if r["tag"] == "INDI" and r["xref"]}
    fams = {r["xref"]: r for r in records if r["tag"] == "FAM" and r["xref"]}

    own: dict[str, dict] = {}
    for xref, rec in indis.items():
        is_dec, reason, name, by, dy = classify_gedcom_indi(rec, birth_cut)
        birth_years = _event_years(rec, BIRTH_EVENT_TAGS)
        marr_years = _event_years(rec, ("MARR",))
        fams_links = [l[3].strip() for l in rec["lines"] if l[0] == 1 and l[2] == "FAMS"]
        famc_links = [l[3].strip() for l in rec["lines"] if l[0] == 1 and l[2] == "FAMC"]
        own[xref] = {
            "legacy": (is_dec, reason, name, by, dy),
            "birth_years": birth_years,
            "marr_years": marr_years,
            "fams": fams_links,
            "famc": famc_links,
        }

    def fam_members(fam_xref: str, tags: tuple[str, ...]) -> list[str]:
        fam = fams.get(fam_xref)
        if not fam:
            return []
        return [l[3].strip() for l in fam["lines"] if l[0] == 1 and l[2] in tags]

    result: dict[str, tuple[bool, str, str, int | None, int | None]] = {}
    for xref, info in own.items():
        is_dec, reason, name, by, dy = info["legacy"]
        if reason == "resn_privacy" or is_dec:
            result[xref] = (is_dec, reason, name, by, dy)
            continue

        birth_years = info["birth_years"]
        new_reason: str | None = None

        # Birth or baptism more than 110 years ago (covers baptisms the legacy rule skips).
        if birth_years and min(birth_years) <= birth_cut:
            new_reason = f"born_on_or_before_{birth_cut}"

        # Marriage more than 90 years ago.
        if new_reason is None:
            marr = list(info["marr_years"])
            for f in info["fams"]:
                if f in fams:
                    marr.extend(_event_years(fams[f], ("MARR",)))
            if marr and min(marr) <= marriage_cut:
                new_reason = f"married_on_or_before_{marriage_cut}"

        # A child born more than 90 years ago.
        if new_reason is None:
            kids: list[int] = []
            for f in info["fams"]:
                for c in fam_members(f, ("CHIL",)):
                    if c in indis and c != xref:
                        kids.extend(_event_years(indis[c], BIRTH_EVENT_TAGS))
            if kids and min(kids) <= marriage_cut:
                new_reason = f"child_born_on_or_before_{marriage_cut}"

        # Own birth unknown and a parent born more than 130 years ago.
        if new_reason is None and not birth_years:
            parents: list[int] = []
            for f in info["famc"]:
                for p in fam_members(f, ("HUSB", "WIFE")):
                    if p in indis and p != xref:
                        parents.extend(_event_years(indis[p], BIRTH_EVENT_TAGS))
            if parents and min(parents) <= parent_cut:
                new_reason = f"parent_born_on_or_before_{parent_cut}"

        if new_reason is None:
            result[xref] = (False, "no_evidence_of_death", name, by, dy)
        elif birth_years and max(birth_years) > LIVING_BIRTH_FLOOR:
            result[xref] = (False, "born_after_1930_no_death", name, by, dy)
        else:
            result[xref] = (True, new_reason, name, by, dy)
    return result


def find_newest_verified_gedcoms(gedcom_dir: Path) -> dict[str, Path]:
    """Find newest <Tree>-verified-YYYY-MM-DD.ged per tree, ignoring backups."""
    by_prefix: dict[str, list[Path]] = defaultdict(list)
    for p in sorted(gedcom_dir.glob("*-verified-*.ged")):
        if ".backup-" in p.name:
            continue
        m = re.match(r"^([A-Za-z0-9]+)-verified-(\d{4}-\d{2}-\d{2})\.ged$", p.name)
        if not m:
            continue
        prefix = m.group(1)
        by_prefix[prefix].append(p)
    newest: dict[str, Path] = {}
    for prefix, paths in sorted(by_prefix.items()):
        paths.sort(key=lambda x: (x.name, x.stat().st_mtime))
        newest[prefix] = paths[-1]
    return newest


def format_ged_line(lvl: int, xref: str | None, tag: str, val: str) -> str:
    parts = [str(lvl)]
    if xref:
        parts.append(xref)
    parts.append(tag)
    if val != "":
        parts.append(val)
    return " ".join(parts)


def redact_gedcom_lines(
    lines: list[tuple[int, str | None, str, str]],
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
) -> tuple[list[tuple[int, str | None, str, str]], bool]:
    """Redact living names across NOTE/PAGE/TEXT lines (joining CONC splits)."""
    out: list[tuple[int, str | None, str, str]] = []
    any_changed = False
    i = 0
    while i < len(lines):
        lvl, xref, tag, val = lines[i]
        if tag in ("NOTE", "PAGE", "TEXT", "TITL", "AUTH", "PUBL", "CONT"):
            # Gather any immediate CONC continuations at lvl+1
            j = i + 1
            joined = val
            while j < len(lines) and lines[j][0] == lvl + 1 and lines[j][2] == "CONC":
                joined += lines[j][3]
                j += 1
            redacted, changed = redact_text_for_gedcom(
                joined, living_name_patterns, extra_term_patterns
            )
            if changed:
                any_changed = True
                # Re-split into 200-char GEDCOM chunks using CONC
                chunk_size = 200
                out.append((lvl, xref, tag, redacted[:chunk_size]))
                for pos in range(chunk_size, len(redacted), chunk_size):
                    out.append((lvl + 1, None, "CONC", redacted[pos : pos + chunk_size]))
            else:
                out.extend(lines[i:j])
            i = j
        else:
            out.append(lines[i])
            i += 1
    return out, any_changed


def strip_obje_refs(
    lines: list[tuple[int, str | None, str, str]],
    dropped_obje_xrefs: set[str],
) -> list[tuple[int, str | None, str, str]]:
    if not dropped_obje_xrefs:
        return lines
    out: list[tuple[int, str | None, str, str]] = []
    skip_above_lvl: int | None = None
    for lvl, xref, tag, val in lines:
        if skip_above_lvl is not None:
            if lvl > skip_above_lvl:
                continue
            skip_above_lvl = None
        if tag == "OBJE" and val.strip() in dropped_obje_xrefs:
            skip_above_lvl = lvl
            continue
        out.append((lvl, xref, tag, val))
    return out


def filter_gedcom(
    src_path: Path,
    dst_path: Path,
    cutoff_year: int,
    side: str,
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
    exclusions: list[dict],
) -> dict:
    records = parse_gedcom(src_path)

    indi_status: dict[str, tuple[bool, str, str, int | None, int | None]] = {}
    living_xrefs: set[str] = set()
    xref_remap: dict[str, str] = {}

    file_status = classify_gedcom_file(records, cutoff_year + 110)
    for rec in records:
        if rec["tag"] == "INDI" and rec["xref"]:
            is_dec, reason, name, by, dy = file_status[rec["xref"]]
            indi_status[rec["xref"]] = (is_dec, reason, name, by, dy)
            if not is_dec and is_opted_in(side, rec["xref"]):
                exclusions.append(
                    {
                        "category": "gedcom_indi_opted_in",
                        "source": f"{src_path.name}:{rec['xref']}",
                        "subject": name or rec["xref"],
                        "reason": "living_allowlist",
                    }
                )
            elif not is_dec:
                living_xrefs.add(rec["xref"])
                exclusions.append(
                    {
                        "category": "gedcom_indi_obfuscated",
                        "source": f"{src_path.name}:{rec['xref']}",
                        "subject": name or rec["xref"],
                        "reason": reason,
                    }
                )

    priv_counter = 1
    for xref in sorted(living_xrefs):
        if not NUMERIC_XREF_RE.match(xref):
            xref_remap[xref] = f"@I_PRIV_{priv_counter:03d}@"
            priv_counter += 1

    # Build 2-hop adjacency graph across FAM records to identify living relatives'
    # first names (spouses, children, grandchildren, siblings) for media filtering.
    adj: dict[str, set[str]] = defaultdict(set)
    for rec in records:
        if rec["tag"] != "FAM":
            continue
        members = [
            val.strip()
            for lvl, _x, tag, val in rec["lines"][1:]
            if lvl == 1 and tag in ("HUSB", "WIFE", "CHIL")
        ]
        for a in members:
            for b in members:
                if a != b:
                    adj[a].add(b)

    fam_living_first_names: dict[str, set[str]] = defaultdict(set)
    xref_living_first_names: dict[str, set[str]] = defaultdict(set)
    for xref, (is_dec, _r, _nm, _by, _dy) in indi_status.items():
        if not is_dec and not is_opted_in(side, xref):
            continue
        hop1 = adj.get(xref, set())
        hop2 = set(hop1)
        for n1 in hop1:
            hop2.update(adj.get(n1, set()))
        hop2.discard(xref)

        deceased_firsts: set[str] = set()
        living_firsts: set[str] = set()
        for nb in hop2:
            if nb not in indi_status:
                continue
            nb_dec, _nr, nb_name, _nby, _ndy = indi_status[nb]
            if not nb_name:
                continue
            first = nb_name.split()[0].strip(".,")
            if len(first) < 3:
                continue
            if nb_dec or is_opted_in(side, nb):
                deceased_firsts.add(first.lower())
            else:
                living_firsts.add(first)

        # Keep only first names that do not collide with a deceased relative in the same neighborhood
        safe_living_firsts = {f for f in living_firsts if f.lower() not in deceased_firsts}
        if safe_living_firsts:
            xref_living_first_names[xref] = safe_living_firsts
            pid = xref.strip("@")
            if pid.startswith("I") and pid[1:].isdigit():
                fam_living_first_names[pid[1:]] = safe_living_firsts

    # Identify OBJE records whose TITL mentions a living person or a 2-hop living relative
    obje_by_xref = {rec["xref"]: rec for rec in records if rec["tag"] == "OBJE" and rec["xref"]}
    obje_to_owners: dict[str, set[str]] = defaultdict(set)
    for rec in records:
        if rec["tag"] == "INDI" and rec["xref"]:
            for _lvl, _x, tag, val in rec["lines"][1:]:
                if tag == "OBJE" and val.strip().startswith("@"):
                    obje_to_owners[val.strip()].add(rec["xref"])

    dropped_obje_xrefs: set[str] = set()
    for oxref, orec in obje_by_xref.items():
        manual_reason = manual_gedcom_object(orec)
        if manual_reason:
            dropped_obje_xrefs.add(oxref)
            exclusions.append(
                {
                    "category": "gedcom_obje_dropped",
                    "source": f"{src_path.name}:{oxref}",
                    "subject": oxref,
                    "reason": manual_reason,
                }
            )
            continue
        titles = " ".join(val for _l, _x, tag, val in orec["lines"] if tag == "TITL")
        if not titles:
            continue
        reason = check_sensitive_text(titles, living_name_patterns, extra_term_patterns)
        if reason is None:
            owner_firsts: set[str] = set()
            for owner in obje_to_owners.get(oxref, set()):
                owner_firsts.update(xref_living_first_names.get(owner, set()))
            for fname, pat in compile_term_patterns(list(owner_firsts)):
                if pat.search(titles):
                    reason = f"obje_title_mentions_living_relative:{fname}"
                    break
        if reason is not None:
            dropped_obje_xrefs.add(oxref)
            exclusions.append(
                {
                    "category": "gedcom_obje_dropped",
                    "source": f"{src_path.name}:{oxref}",
                    "subject": titles[:80],
                    "reason": reason,
                }
            )

    def remap_val(val: str) -> str:
        s = val.strip()
        return xref_remap.get(s, val)

    filtered_indi_fam: list[dict] = []
    referenced_xrefs: set[str] = set()

    def collect_refs(lines: list[tuple[int, str | None, str, str]]) -> None:
        for _lvl, _x, _tag, val in lines:
            for m in re.findall(r"@[^@]+@", val):
                referenced_xrefs.add(m)

    fam_stripped_count = 0
    redacted_notes_count = 0
    for rec in records:
        tag = rec["tag"]
        xref = rec["xref"]
        if tag == "INDI" and xref:
            if xref in living_xrefs:
                new_xref = xref_remap.get(xref, xref)
                stub_lines: list[tuple[int, str | None, str, str]] = [
                    (0, new_xref, "INDI", ""),
                    (1, None, "NAME", "Living /Private/"),
                ]
                for lvl, _x, t, v in rec["lines"][1:]:
                    if lvl == 1 and t == "SEX":
                        stub_lines.append((1, None, "SEX", v))
                    elif lvl == 1 and t in ("FAMS", "FAMC"):
                        stub_lines.append((1, None, t, v))
                filtered_indi_fam.append({"xref": new_xref, "tag": "INDI", "lines": stub_lines})
                collect_refs(stub_lines)
            else:
                cleaned_lines = strip_obje_refs(rec["lines"], dropped_obje_xrefs)
                cleaned_lines, changed = redact_gedcom_lines(
                    cleaned_lines, living_name_patterns, extra_term_patterns
                )
                if changed:
                    redacted_notes_count += 1
                if is_opted_in(side, xref) and not indi_status[xref][0]:
                    marked = []
                    inserted = False
                    for line in cleaned_lines:
                        marked.append(line)
                        if not inserted and line[0] == 1 and line[2] == "SEX":
                            marked.append((1, None, "_LIVING", "Y"))
                            inserted = True
                    if not inserted:
                        marked.insert(1, (1, None, "_LIVING", "Y"))
                    cleaned_lines = marked
                filtered_indi_fam.append({"xref": xref, "tag": "INDI", "lines": cleaned_lines})
                collect_refs(cleaned_lines)
        elif tag == "FAM" and xref:
            spouses = [
                v.strip()
                for lvl, _x, t, v in rec["lines"][1:]
                if lvl == 1 and t in ("HUSB", "WIFE")
            ]
            # Opted-in living spouses are not in living_xrefs, so their family
            # events stay unless the other spouse is still a placeholder.
            has_living_spouse = any(sp in living_xrefs for sp in spouses)
            if has_living_spouse:
                fam_stripped_count += 1
                new_lines: list[tuple[int, str | None, str, str]] = [(0, xref, "FAM", "")]
                for lvl, _x, t, v in rec["lines"][1:]:
                    if lvl == 1 and t in ("HUSB", "WIFE", "CHIL"):
                        new_lines.append((1, None, t, remap_val(v)))
                filtered_indi_fam.append({"xref": xref, "tag": "FAM", "lines": new_lines})
                collect_refs(new_lines)
                exclusions.append(
                    {
                        "category": "gedcom_fam_events_stripped",
                        "source": f"{src_path.name}:{xref}",
                        "subject": xref,
                        "reason": "living_spouse",
                    }
                )
            else:
                new_lines = []
                for lvl, x, t, v in rec["lines"]:
                    if lvl == 1 and t in ("HUSB", "WIFE", "CHIL"):
                        new_lines.append((lvl, x, t, remap_val(v)))
                    else:
                        new_lines.append((lvl, x, t, v))
                new_lines = strip_obje_refs(new_lines, dropped_obje_xrefs)
                new_lines, changed = redact_gedcom_lines(
                    new_lines, living_name_patterns, extra_term_patterns
                )
                if changed:
                    redacted_notes_count += 1
                filtered_indi_fam.append({"xref": xref, "tag": "FAM", "lines": new_lines})
                collect_refs(new_lines)

    other_by_xref = {
        rec["xref"]: rec
        for rec in records
        if rec["tag"] not in ("HEAD", "TRLR", "INDI", "FAM")
        and rec["xref"]
        and rec["xref"] not in dropped_obje_xrefs
    }
    for rec in records:
        if rec["tag"] == "HEAD":
            collect_refs(rec["lines"])

    queue = list(referenced_xrefs)
    kept_other_xrefs: set[str] = set()
    while queue:
        xr = queue.pop()
        if xr in kept_other_xrefs or xr not in other_by_xref:
            continue
        kept_other_xrefs.add(xr)
        for _lvl, _x, _t, val in other_by_xref[xr]["lines"]:
            for m in re.findall(r"@[^@]+@", val):
                if m not in kept_other_xrefs and m in other_by_xref:
                    queue.append(m)

    out_lines: list[str] = []
    indi_fam_iter = iter(filtered_indi_fam)
    dropped_other = 0
    for rec in records:
        tag = rec["tag"]
        xref = rec["xref"]
        if tag == "HEAD":
            for lvl, x, t, v in rec["lines"]:
                if lvl == 1 and t == "NOTE":
                    v = f"Public deceased-only copy (living obfuscated) derived from {src_path.name}"
                out_lines.append(format_ged_line(lvl, x, t, v))
        elif tag in ("INDI", "FAM"):
            frec = next(indi_fam_iter)
            for lvl, x, t, v in frec["lines"]:
                out_lines.append(format_ged_line(lvl, x, t, v))
        elif tag == "TRLR":
            out_lines.append("0 TRLR")
        else:
            if xref and xref in kept_other_xrefs:
                clines, changed = redact_gedcom_lines(
                    rec["lines"], living_name_patterns, extra_term_patterns
                )
                if changed:
                    redacted_notes_count += 1
                for lvl, x, t, v in clines:
                    out_lines.append(format_ged_line(lvl, x, t, v))
            else:
                if xref not in dropped_obje_xrefs:
                    dropped_other += 1
                    exclusions.append(
                        {
                            "category": f"gedcom_{tag.lower()}_dropped",
                            "source": f"{src_path.name}:{xref}",
                            "subject": xref or tag,
                            "reason": "unreferenced_after_obfuscation",
                        }
                    )

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    return {
        "side": side,
        "source_file": src_path.name,
        "output_file": dst_path.name,
        "total_indi": len(indi_status),
        "deceased_indi": len(indi_status) - len(living_xrefs),
        "living_stubs": len(living_xrefs),
        "remapped_xrefs": len(xref_remap),
        "fam_events_stripped": fam_stripped_count,
        "dropped_obje_records": len(dropped_obje_xrefs),
        "dropped_unreferenced_records": dropped_other,
        "redacted_records": redacted_notes_count,
        "fam_living_first_names": fam_living_first_names,
    }


def is_sensitive_1940_plus_record(rec_txt_path: Path) -> tuple[bool, str]:
    """Return (should_exclude, reason) for an Ancestry record-*.txt file."""
    text = rec_txt_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    collection = ""
    for line in lines[:5]:
        if line.startswith("Collection:"):
            collection = line[len("Collection:") :].strip()
            break
    coll_lower = collection.lower()
    if not any(kw in coll_lower for kw in SENSITIVE_COLLECTION_KEYWORDS):
        return False, ""

    coll_years = extract_all_years(collection)
    if coll_years:
        if min(coll_years) >= 1940:
            return True, f"sensitive_collection_1940_plus:{collection}"
        if max(coll_years) < 1940:
            return False, ""

    date_labels = (
        "residence date",
        "residence year",
        "census year",
        "year",
        "publication date",
        "obituary date",
        "death date",
        "event date",
        "registration date",
        "voter registration date",
        "yearbook date",
    )
    found_years: list[int] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        low = stripped.lower()
        if low in date_labels and idx + 1 < len(lines):
            found_years.extend(extract_all_years(lines[idx + 1]))
        elif low.startswith("citation") and idx + 2 < len(lines):
            for j in range(idx + 1, min(idx + 5, len(lines))):
                found_years.extend(extract_all_years(lines[j]))

    if found_years:
        if max(found_years) >= 1940:
            return True, f"sensitive_record_dated_{max(found_years)}:{collection}"
        return False, ""

    detail_text = text.split("\nSource\n", 1)[0]
    detail_years = [y for y in extract_all_years(detail_text) if 1800 <= y <= 2029]
    if detail_years:
        if max(detail_years) >= 1940:
            return True, f"sensitive_record_detail_year_{max(detail_years)}:{collection}"
        return False, ""

    return True, f"sensitive_collection_undated:{collection}"


def filter_ancestry_archive(
    src_root: Path,
    dst_root: Path,
    cutoff_year: int,
    ged_living_pids_by_side: dict[str, set[str]],
    fam_living_firsts_by_side: dict[str, dict[str, set[str]]],
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    unique_living_first_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
    exclusions: list[dict],
) -> dict:
    stats = {
        "people_total": 0,
        "people_included": 0,
        "people_excluded_living": 0,
        "files_included": 0,
        "files_excluded": 0,
        "images_included": 0,
        "lfs_bytes": 0,
    }

    for side in ("buff", "patten"):
        side_src = src_root / side
        if not side_src.is_dir():
            continue
        side_dst = dst_root / side
        side_dst.mkdir(parents=True, exist_ok=True)

        pcsv = side_src / "people.csv"
        mcsv = side_src / "manifest.csv"
        if not pcsv.is_file():
            continue

        ged_living_pids = ged_living_pids_by_side.get(side, set())
        fam_firsts = fam_living_firsts_by_side.get(side, {})

        person_rows: list[dict] = []
        person_is_deceased: dict[str, bool] = {}
        with pcsv.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            p_fieldnames = reader.fieldnames or []
            for row in reader:
                stats["people_total"] += 1
                pid = (row.get("person_id") or "").strip()
                name = (row.get("full_name") or "").strip()
                by = extract_min_year(row.get("birth_year"))
                dy = extract_min_year(row.get("death_year"))
                name_hit = check_sensitive_text(name, living_name_patterns, extra_term_patterns)
                manual_reason = MANUAL.person(side, pid)
                opted = pid in ALLOWLIST_PIDS.get(side, set())
                if manual_reason:
                    is_dec = False
                    reason = manual_reason
                elif opted and (name_hit is None or name_hit.split(":", 1)[-1].lower() in {n.lower() for n in ALLOWLIST_NAMES}):
                    is_dec = True
                    reason = "living_allowlist"
                elif pid in ged_living_pids:
                    is_dec = False
                    reason = "classified_living_in_verified_gedcom"
                elif pid in GED_DECEASED_PIDS.get(side, set()):
                    is_dec = True
                    reason = "classified_deceased_in_verified_gedcom"
                elif name_hit is not None:
                    is_dec = False
                    reason = name_hit
                elif dy is not None:
                    is_dec = True
                    reason = "death_year"
                elif by is not None and by <= cutoff_year:
                    is_dec = True
                    reason = f"born_on_or_before_{cutoff_year}"
                else:
                    is_dec = False
                    reason = "no_death_and_not_over_110"
                person_is_deceased[pid] = is_dec
                if is_dec:
                    stats["people_included"] += 1
                    person_rows.append(row)
                else:
                    stats["people_excluded_living"] += 1
                    exclusions.append(
                        {
                            "category": "ancestry_person_excluded",
                            "source": f"ancestry-archive/{side}/people.csv:{pid}",
                            "subject": name or pid,
                            "reason": reason,
                        }
                    )

        with (side_dst / "people.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=p_fieldnames)
            writer.writeheader()
            writer.writerows(person_rows)

        if mcsv.is_file():
            with mcsv.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                m_fieldnames = reader.fieldnames or []
                m_rows = [
                    r
                    for r in reader
                    if person_is_deceased.get((r.get("person_id") or "").strip(), False)
                ]
            with (side_dst / "manifest.csv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=m_fieldnames)
                writer.writeheader()
                writer.writerows(m_rows)

        people_src = side_src / "people"
        if not people_src.is_dir():
            continue

        living_attached_stems: set[str] = set()
        for pfolder in people_src.iterdir():
            if not pfolder.is_dir():
                continue
            pid = pfolder.name.rsplit("_", 1)[-1]
            if not person_is_deceased.get(pid, False):
                for fp in pfolder.iterdir():
                    if fp.is_file() and (
                        fp.name.startswith("record-") or fp.name.startswith("media-")
                    ):
                        living_attached_stems.add(fp.stem)

        people_dst = side_dst / "people"
        people_dst.mkdir(parents=True, exist_ok=True)

        for pfolder in sorted(people_src.iterdir()):
            if not pfolder.is_dir():
                continue
            pid = pfolder.name.rsplit("_", 1)[-1]
            if not person_is_deceased.get(pid, False):
                continue

            by_stem: dict[str, list[Path]] = defaultdict(list)
            for fp in sorted(pfolder.iterdir()):
                if fp.is_file():
                    by_stem[fp.stem].append(fp)

            local_firsts = fam_firsts.get(pid, set())
            local_first_pats = compile_term_patterns(list(local_firsts)) if local_firsts else []

            dst_pfolder = people_dst / pfolder.name

            for stem, files in sorted(by_stem.items()):
                rel_base = f"ancestry-archive/{side}/people/{pfolder.name}/{stem}"
                exclude_reason: str | None = None

                if stem.startswith("deferred-"):
                    exclude_reason = "deferred_stub"
                elif stem in living_attached_stems:
                    exclude_reason = "attached_to_living_person"
                else:
                    txt_file = next((f for f in files if f.suffix.lower() == ".txt"), None)
                    htm_file = next(
                        (f for f in files if f.suffix.lower() in (".htm", ".html")), None
                    )
                    docx_file = next((f for f in files if f.suffix.lower() == ".docx"), None)

                    if stem.startswith("record-") and txt_file is not None:
                        is_1940_sens, r1940 = is_sensitive_1940_plus_record(txt_file)
                        if is_1940_sens:
                            exclude_reason = r1940

                    if exclude_reason is None and txt_file is not None:
                        txt_content = txt_file.read_text(encoding="utf-8", errors="replace")
                        exclude_reason = check_sensitive_text(
                            txt_content, living_name_patterns, extra_term_patterns
                        )
                        if exclude_reason is None and (stem.startswith("media-") or stem == "facts"):
                            for fname, pat in local_first_pats:
                                if pat.search(txt_content):
                                    exclude_reason = f"mentions_living_family_member:{fname}"
                                    break
                            if exclude_reason is None:
                                for fname, pat in unique_living_first_patterns:
                                    if pat.search(txt_content):
                                        exclude_reason = f"mentions_unique_living_first_name:{fname}"
                                        break

                    if exclude_reason is None and htm_file is not None:
                        htm_content = htm_file.read_text(encoding="utf-8", errors="replace")
                        exclude_reason = check_sensitive_text(
                            htm_content, living_name_patterns, extra_term_patterns
                        )

                    if exclude_reason is None and docx_file is not None:
                        docx_text = extract_docx_text(docx_file)
                        if docx_text:
                            exclude_reason = check_sensitive_text(
                                docx_text, living_name_patterns, extra_term_patterns
                            )

                if exclude_reason is not None:
                    for fp in files:
                        stats["files_excluded"] += 1
                        exclusions.append(
                            {
                                "category": "ancestry_file_excluded",
                                "source": f"{rel_base}{fp.suffix}",
                                "subject": pfolder.name,
                                "reason": exclude_reason,
                            }
                        )
                    continue

                dst_pfolder.mkdir(parents=True, exist_ok=True)
                for fp in files:
                    shutil.copy2(fp, dst_pfolder / fp.name)
                    stats["files_included"] += 1
                    ext = fp.suffix.lower()
                    if ext in LFS_EXTENSIONS:
                        stats["lfs_bytes"] += fp.stat().st_size
                    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff"):
                        stats["images_included"] += 1

    return stats


def filter_records_and_media(
    src_records: Path,
    src_media: Path,
    dst_records: Path,
    dst_media: Path,
    living_name_patterns: list[tuple[str, re.Pattern[str]]],
    extra_term_patterns: list[tuple[str, re.Pattern[str]]],
    exclusions: list[dict],
) -> dict:
    stats = {
        "files_included": 0,
        "files_excluded": 0,
        "images_included": 0,
        "lfs_bytes": 0,
    }

    for label, sroot, droot in (
        ("records", src_records, dst_records),
        ("media", src_media, dst_media),
    ):
        if not sroot.is_dir():
            continue
        for dp, _dns, fns in os.walk(sroot):
            dp_path = Path(dp)
            rel_dir = dp_path.relative_to(sroot)
            folder_human = rel_dir.name.replace("-", " ")
            folder_reason = check_sensitive_text(
                folder_human, living_name_patterns, extra_term_patterns
            )
            for fn in sorted(fns):
                fp = dp_path / fn
                rel_path = f"{label}/{rel_dir / fn}" if str(rel_dir) != "." else f"{label}/{fn}"
                exclude_reason = folder_reason

                if exclude_reason is None:
                    fn_low = fn.lower()
                    if any(kw in fn_low for kw in SENSITIVE_FILENAME_KEYWORDS):
                        yrs = extract_all_years(fn)
                        if yrs and max(yrs) >= 1940:
                            exclude_reason = f"sensitive_filename_dated_{max(yrs)}"

                if exclude_reason is None:
                    fn_human = re.sub(r"[_-]+", " ", fp.stem)
                    exclude_reason = check_sensitive_text(
                        fn_human, living_name_patterns, extra_term_patterns
                    )

                if exclude_reason is None and fp.suffix.lower() in TEXT_EXTENSIONS:
                    txt = fp.read_text(encoding="utf-8", errors="replace")
                    exclude_reason = check_sensitive_text(
                        txt, living_name_patterns, extra_term_patterns
                    )

                if exclude_reason is not None:
                    stats["files_excluded"] += 1
                    exclusions.append(
                        {
                            "category": f"{label}_file_excluded",
                            "source": rel_path,
                            "subject": rel_dir.name if str(rel_dir) != "." else fn,
                            "reason": exclude_reason,
                        }
                    )
                    continue

                out_dir = droot / rel_dir
                out_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, out_dir / fn)
                stats["files_included"] += 1
                ext = fp.suffix.lower()
                if ext in LFS_EXTENSIONS:
                    stats["lfs_bytes"] += fp.stat().st_size
                if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff"):
                    stats["images_included"] += 1

    return stats


def collect_unique_living_first_names(
    gedcom_dir: Path,
    ancestry_dir: Path,
    cutoff_year: int,
    ged_living_pids: dict[str, set[str]],
) -> set[str]:
    """Return first names of living GEDCOM people that never belong to any deceased person."""
    living_firsts: set[str] = set()
    deceased_firsts_lower: set[str] = set()

    for prefix, path in find_newest_verified_gedcoms(gedcom_dir).items():
        side = prefix.lower()
        recs = parse_gedcom(path)
        file_status = classify_gedcom_file(recs, cutoff_year + 110)
        for rec in recs:
            if rec["tag"] == "INDI" and rec["xref"]:
                is_dec, _r, name, _by, _dy = file_status[rec["xref"]]
                if not name or "[" in name:
                    continue
                first = name.split()[0].strip(".,")
                if len(first) < 4:
                    continue
                if is_dec or is_opted_in(side, rec["xref"]):
                    deceased_firsts_lower.add(first.lower())
                else:
                    living_firsts.add(first)

    for side in ("buff", "patten"):
        pcsv = ancestry_dir / side / "people.csv"
        if not pcsv.is_file():
            continue
        with pcsv.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                pid = (row.get("person_id") or "").strip()
                name = (row.get("full_name") or "").strip()
                if not name or "[" in name:
                    continue
                by = extract_min_year(row.get("birth_year"))
                dy = extract_min_year(row.get("death_year"))
                is_dec = (pid not in ged_living_pids[side]) and (
                    dy is not None or (by is not None and by <= cutoff_year)
                )
                first = name.split()[0].strip(".,")
                if is_dec and len(first) >= 3:
                    deceased_firsts_lower.add(first.lower())

    return {f for f in living_firsts if f.lower() not in deceased_firsts_lower}


def collect_all_living_names(
    gedcom_dir: Path,
    ancestry_dir: Path,
    cutoff_year: int,
) -> tuple[set[str], dict[str, set[str]]]:
    """Collect living name variants from verified GEDCOMs and Ancestry people.csv."""
    ged_living_names: set[str] = set()
    deceased_names_lower: set[str] = set()
    ged_living_pids: dict[str, set[str]] = defaultdict(set)

    for prefix, path in find_newest_verified_gedcoms(gedcom_dir).items():
        side = prefix.lower()
        recs = parse_gedcom(path)
        file_status = classify_gedcom_file(recs, cutoff_year + 110)
        for rec in recs:
            if rec["tag"] == "INDI" and rec["xref"]:
                is_dec, _reason, name, _by, _dy = file_status[rec["xref"]]
                pid_all = rec["xref"].strip("@")
                if is_dec and pid_all.startswith("I") and pid_all[1:].isdigit():
                    GED_DECEASED_PIDS[side].add(pid_all[1:])
                if is_dec:
                    for v in name_variants(name):
                        deceased_names_lower.add(v.lower())
                elif is_opted_in(side, rec["xref"]):
                    for v in name_variants(name):
                        ALLOWLIST_NAMES.add(v)
                    pid = rec["xref"].strip("@")
                    if pid.startswith("I") and pid[1:].isdigit():
                        ALLOWLIST_PIDS[side].add(pid[1:])
                else:
                    for v in name_variants(name):
                        ged_living_names.add(v)
                    pid = rec["xref"].strip("@")
                    if pid.startswith("I") and pid[1:].isdigit():
                        ged_living_pids[side].add(pid[1:])

    csv_living_names: set[str] = set()
    for side in ("buff", "patten"):
        pcsv = ancestry_dir / side / "people.csv"
        if not pcsv.is_file():
            continue
        with pcsv.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                pid = (row.get("person_id") or "").strip()
                name = (row.get("full_name") or "").strip()
                by = extract_min_year(row.get("birth_year"))
                dy = extract_min_year(row.get("death_year"))
                is_dec = (pid not in ged_living_pids[side]) and (
                    dy is not None or (by is not None and by <= cutoff_year)
                )
                if is_dec:
                    for v in name_variants(name):
                        deceased_names_lower.add(v.lower())
                else:
                    for v in name_variants(name):
                        csv_living_names.add(v)

    # Always keep GEDCOM living names; drop undated CSV-only duplicates that
    # collide with a confirmed-deceased ancestor's exact name.
    all_living = set(ged_living_names)
    for v in csv_living_names:
        vl = v.lower()
        if not any(vl in dn for dn in deceased_names_lower):
            all_living.add(v)

    opted_lower = {n.lower() for n in ALLOWLIST_NAMES}
    if opted_lower:
        all_living = {n for n in all_living if n.lower() not in opted_lower}

    return all_living, ged_living_pids


def audit_repo(
    repo_dir: Path,
    living_names: set[str],
    extra_terms: list[str],
) -> list[dict]:
    """Scan all managed text files and filenames in repo_dir for living names or sensitive terms."""
    living_pats = compile_term_patterns(list(living_names))
    extra_pats = compile_term_patterns(extra_terms)
    hits: list[dict] = []

    for sub in MANAGED_SUBDIRS:
        sdir = repo_dir / sub
        if not sdir.is_dir():
            continue
        for dp, _dns, fns in os.walk(sdir):
            dp_path = Path(dp)
            for fn in sorted(fns):
                fp = dp_path / fn
                rel = str(fp.relative_to(repo_dir))
                rel_human = re.sub(r"[_/\-]+", " ", rel)
                reason = check_sensitive_text(rel_human, living_pats, extra_pats)
                if reason:
                    hits.append({"file": rel, "where": "path", "reason": reason})
                if fp.suffix.lower() in TEXT_EXTENSIONS:
                    txt = fp.read_text(encoding="utf-8", errors="replace")
                    reason = check_sensitive_text(txt, living_pats, extra_pats)
                    if reason:
                        hits.append({"file": rel, "where": "content", "reason": reason})
                elif fp.suffix.lower() == ".docx":
                    txt = extract_docx_text(fp)
                    if txt:
                        reason = check_sensitive_text(txt, living_pats, extra_pats)
                        if reason:
                            hits.append({"file": rel, "where": "docx_content", "reason": reason})
    return hits


class ManualExclusions:
    """Private, persistent list of people, folders, and files never to publish."""

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str]] = []

    def load(self, path: Path) -> None:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames != ["type", "value", "reason"]:
                raise SystemExit(f"Invalid manual exclusion file header: {path}")
            for row in reader:
                typ = (row.get("type") or "").strip()
                val = (row.get("value") or "").strip()
                reason = (row.get("reason") or "").strip() or "possibly_living_person"
                if typ not in {"person", "folder", "item", "file"} or not val:
                    raise SystemExit(f"Invalid manual exclusion entry in {path}")
                if typ == "person":
                    side, sep, pid = val.partition(":")
                    if side not in {"buff", "patten"} or not sep or not pid:
                        raise SystemExit(f"Invalid manual person exclusion in {path}")
                else:
                    parts = val.rstrip("/").split("/")
                    if parts[0] not in MANAGED_SUBDIRS or ".." in parts or "." in parts:
                        raise SystemExit(f"Invalid manual exclusion path in {path}")
                    val = val.rstrip("/")
                self.entries.append((typ, val, f"manual_exclusion:{reason}"))

    def person(self, side: str, pid: str) -> str | None:
        for typ, val, reason in self.entries:
            if typ == "person" and val == f"{side}:{pid}":
                return reason
        return None

    def match(self, rel: str) -> str | None:
        parts = rel.split("/")
        if len(parts) >= 4 and parts[0] == "ancestry-archive" and parts[2] == "people":
            reason = self.person(parts[1], parts[3].rsplit("_", 1)[-1])
            if reason:
                return reason
        path = Path(rel)
        stem = str(path.with_suffix(""))
        for typ, val, reason in self.entries:
            if typ == "folder" and (rel == val or rel.startswith(val + "/")):
                return reason
            if typ == "item" and stem == val:
                return reason
            if typ == "file" and rel == val:
                return reason
        return None


MANUAL = ManualExclusions()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def apply_manual_exclusions(
    source_dir: Path,
    repo_dir: Path,
    exclusions: list[dict],
    rec_media_stats: dict,
    ancestry_stats: dict,
) -> None:
    """Remove listed files and byte-identical copies of excluded binary files."""
    if not MANUAL.entries:
        return

    def files_under(root: Path) -> list[Path]:
        out: list[Path] = []
        for sub in MANAGED_SUBDIRS:
            base = root / sub
            if base.is_dir():
                out.extend(p for p in base.rglob("*") if p.is_file())
        return out

    binary_sizes: dict[int, set[str]] = defaultdict(set)
    for fp in files_under(source_dir):
        rel = fp.relative_to(source_dir).as_posix()
        if fp.suffix.lower() in LFS_EXTENSIONS and MANUAL.match(rel):
            binary_sizes[fp.stat().st_size].add(file_sha256(fp))

    published = files_under(repo_dir)
    remove: dict[Path, str] = {}
    for fp in published:
        rel = fp.relative_to(repo_dir).as_posix()
        reason = MANUAL.match(rel)
        if reason:
            remove[fp] = reason
        elif fp.suffix.lower() in LFS_EXTENSIONS:
            size = fp.stat().st_size
            if size in binary_sizes and file_sha256(fp) in binary_sizes[size]:
                for sibling in fp.parent.glob("*"):
                    if sibling.is_file() and sibling.stem == fp.stem:
                        remove[sibling] = "manual_exclusion:duplicate_of_excluded_file"

    for fp in sorted(remove):
        rel = fp.relative_to(repo_dir).as_posix()
        stats = ancestry_stats if rel.startswith("ancestry-archive/") else rec_media_stats
        if not rel.startswith("gedcom/"):
            stats["files_included"] -= 1
            stats["files_excluded"] += 1
            if fp.suffix.lower() in LFS_EXTENSIONS:
                stats["lfs_bytes"] -= fp.stat().st_size
            if fp.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff"}:
                stats["images_included"] -= 1
        fp.unlink()
        exclusions.append(
            {
                "category": "manual_file_excluded",
                "source": rel,
                "subject": fp.parent.name,
                "reason": remove[fp],
            }
        )

    # Remove index rows for manually excluded people, including CSV-only rows.
    for side in ("buff", "patten"):
        for name in ("people.csv", "manifest.csv"):
            index = repo_dir / "ancestry-archive" / side / name
            if not index.is_file():
                continue
            with index.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh)
                fields = reader.fieldnames or []
                rows = list(reader)
            kept = [r for r in rows if not MANUAL.person(side, (r.get("person_id") or "").strip())]
            if len(kept) != len(rows):
                with index.open("w", encoding="utf-8", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(kept)

    for side in ("buff", "patten"):
        people = repo_dir / "ancestry-archive" / side / "people"
        if people.is_dir():
            for folder in people.iterdir():
                if folder.is_dir() and not any(folder.iterdir()):
                    folder.rmdir()


def audit_manual_exclusions(repo_dir: Path) -> list[dict]:
    hits: list[dict] = []
    for sub in MANAGED_SUBDIRS:
        base = repo_dir / sub
        if not base.is_dir():
            continue
        for fp in sorted(base.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(repo_dir).as_posix()
            reason = MANUAL.match(rel)
            if reason:
                hits.append({"file": rel, "where": "path", "reason": reason})
            elif fp.suffix.lower() == ".ged":
                for rec in parse_gedcom(fp):
                    if rec["tag"] == "OBJE" and manual_gedcom_object(rec):
                        hits.append(
                            {
                                "file": rel,
                                "where": "gedcom_object",
                                "reason": "manual_exclusion",
                            }
                        )
    for side in ("buff", "patten"):
        for name in ("people.csv", "manifest.csv"):
            index = repo_dir / "ancestry-archive" / side / name
            if index.is_file():
                with index.open("r", encoding="utf-8-sig", newline="") as fh:
                    for row in csv.DictReader(fh):
                        reason = MANUAL.person(side, (row.get("person_id") or "").strip())
                        if reason:
                            hits.append(
                                {
                                    "file": index.relative_to(repo_dir).as_posix(),
                                    "where": "index",
                                    "reason": reason,
                                }
                            )
    return hits


def manual_gedcom_object(rec: dict) -> str | None:
    for _lvl, _x, tag, val in rec["lines"]:
        if tag == "FILE":
            value = val.strip().replace(chr(92), "/")
            for sub in MANAGED_SUBDIRS:
                marker = f"/{sub}/"
                if value.startswith(sub + "/"):
                    reason = MANUAL.match(value)
                    if reason:
                        return reason
                elif marker in value:
                    reason = MANUAL.match(sub + "/" + value.split(marker, 1)[1])
                    if reason:
                        return reason
    return None


def write_exclusions_csv(path: Path, exclusions: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["category", "source", "subject", "reason"])
        writer.writeheader()
        writer.writerows(exclusions)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Filter and audit genealogy data for public Git repo."
    )
    parser.add_argument("--source-dir", type=Path, default=Path("/home/box/genealogy"))
    parser.add_argument(
        "--repo-dir", type=Path, default=Path("/home/box/genealogy/repo-sync/family-tree")
    )
    parser.add_argument(
        "--excluded-csv", type=Path, default=Path("/home/box/genealogy/repo-sync/excluded.csv")
    )
    parser.add_argument(
        "--sensitive-terms",
        type=Path,
        default=Path("/home/box/genealogy/repo-sync/sensitive-terms.txt"),
    )
    parser.add_argument(
        "--manual-exclusions",
        type=Path,
        default=None,
        help="Private CSV of persistent exclusions (default: manual-exclusions.csv "
        "beside --excluded-csv).",
    )
    parser.add_argument(
        "--living-allowlist",
        type=Path,
        default=None,
        help="Opt-in CSV of living people to publish in full "
        "(default: living-allowlist.csv beside --excluded-csv). Missing file means empty.",
    )
    parser.add_argument(
        "--audit-only", action="store_true", help="Only run privacy audit on --repo-dir."
    )
    args = parser.parse_args()

    manual_path = args.manual_exclusions or args.excluded_csv.parent / "manual-exclusions.csv"
    if manual_path.resolve() == args.excluded_csv.resolve():
        parser.error("--manual-exclusions must differ from the output --excluded-csv")
    if manual_path.is_file():
        MANUAL.load(manual_path)
    elif (
        args.manual_exclusions is not None
        or manual_path == Path("/home/box/genealogy/repo-sync/manual-exclusions.csv")
    ):
        parser.error(f"Manual exclusion file not found: {manual_path}")

    allow_path = args.living_allowlist or args.excluded_csv.parent / "living-allowlist.csv"
    load_living_allowlist(allow_path)

    cutoff_year = now_et().year - 110
    gedcom_dir = args.source_dir / "gedcom"
    ancestry_dir = args.source_dir / "ancestry-archive"
    extra_terms = load_extra_sensitive_terms(args.sensitive_terms)
    living_names, ged_living_pids = collect_all_living_names(gedcom_dir, ancestry_dir, cutoff_year)

    if args.audit_only:
        hits = audit_repo(args.repo_dir, living_names, extra_terms)
        hits.extend(audit_manual_exclusions(args.repo_dir))
        print(
            json.dumps(
                {"audit_passed": len(hits) == 0, "hit_count": len(hits), "hits": hits[:25]},
                indent=2,
            )
        )
        return 0 if not hits else 2

    unique_living_firsts = collect_unique_living_first_names(
        gedcom_dir, ancestry_dir, cutoff_year, ged_living_pids
    )
    unique_living_first_pats = compile_term_patterns(list(unique_living_firsts))
    living_pats = compile_term_patterns(list(living_names))
    extra_pats = compile_term_patterns(extra_terms)

    for sub in MANAGED_SUBDIRS:
        target = args.repo_dir / sub
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)

    exclusions: list[dict] = []
    ged_summaries: list[dict] = []
    fam_firsts_by_side: dict[str, dict[str, set[str]]] = {}

    for prefix, src_ged in find_newest_verified_gedcoms(gedcom_dir).items():
        side = prefix.lower()
        dst_ged = args.repo_dir / "gedcom" / f"{prefix}-verified.ged"
        gsum = filter_gedcom(
            src_ged,
            dst_ged,
            cutoff_year,
            side,
            living_pats,
            extra_pats,
            exclusions,
        )
        fam_firsts_by_side[side] = gsum.pop("fam_living_first_names")
        ged_summaries.append(gsum)

    rec_media_stats = filter_records_and_media(
        args.source_dir / "records",
        args.source_dir / "media",
        args.repo_dir / "records",
        args.repo_dir / "media",
        living_pats,
        extra_pats,
        exclusions,
    )

    ancestry_stats = filter_ancestry_archive(
        ancestry_dir,
        args.repo_dir / "ancestry-archive",
        cutoff_year,
        ged_living_pids,
        fam_firsts_by_side,
        living_pats,
        unique_living_first_pats,
        extra_pats,
        exclusions,
    )

    apply_manual_exclusions(
        args.source_dir, args.repo_dir, exclusions, rec_media_stats, ancestry_stats
    )

    write_exclusions_csv(args.excluded_csv, exclusions)

    hits = audit_repo(args.repo_dir, living_names, extra_terms)
    hits.extend(audit_manual_exclusions(args.repo_dir))

    total_lfs_bytes = rec_media_stats["lfs_bytes"] + ancestry_stats["lfs_bytes"]
    summary = {
        "cutoff_year": cutoff_year,
        "gedcoms": ged_summaries,
        "records_and_media": rec_media_stats,
        "ancestry_archive": ancestry_stats,
        "total_lfs_bytes": total_lfs_bytes,
        "total_lfs_mb": round(total_lfs_bytes / (1024 * 1024), 2),
        "total_exclusions": len(exclusions),
        "audit_passed": len(hits) == 0,
        "audit_hit_count": len(hits),
        "audit_hits": hits[:25],
    }
    print(json.dumps(summary, indent=2))
    return 0 if not hits else 2


if __name__ == "__main__":
    sys.exit(main())
