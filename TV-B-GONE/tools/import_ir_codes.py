from __future__ import annotations

import argparse
import json
import re
import shutil
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / "src" / "IR_CODES-505.h"
MARKER = "// BEGIN GENERATED IR CODES >= 506"
SOURCE_DIRS = ("ACs", "Projectors", "TV_Tuner", "TVs", "Universal_TV_Remotes")
POWER_NAME = re.compile(
    r"^(?:power(?:[_ -]?(?:on|off|toggle))?|pwr|standby|"
    r"on[_ -]off|off[_ -]on|turn[_ -]?(?:on|off)|"
    r"switch[_ -]?(?:on|off)|on|off)$",
    re.IGNORECASE,
)
PROTOCOLS = {
    "NEC": ("NEC", 32),
    "NECext": ("NECext", 32),
    "Samsung32": ("Samsung", 32),
    "SIRC": ("Sony", 0),
    "RC5": ("RC5", 0),
    "RC6": ("RC6", 20),
    "Kaseikyo": ("Panasonic", 48),
    "Pioneer": ("Pioneer", 64),
    "RCA": ("RCA", 12),
}


def parse_file(path: Path) -> list[dict[str, object]] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    if text.startswith("\ufeff"):
        text = text[1:]
    if not re.search(r"(?m)^Filetype: (?:IR signals file|Bruce IR File)\s*$", text):
        return None

    entries: list[dict[str, object]] = []
    current: dict[str, object] = {}
    for line in text.splitlines():
        if line.startswith("name:"):
            if current:
                entries.append(current)
            current = {"name": line.partition(":")[2].strip()}
            continue
        if ":" not in line or not current:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "data":
            current.setdefault("data", []).extend(int(item) for item in value.split())
        elif key in {"type", "protocol", "frequency", "address", "command"}:
            current[key] = value
    if current:
        entries.append(current)
    return entries


def parse_value(value: str) -> int:
    return int.from_bytes(bytes(int(part, 16) for part in value.split()), "little")


def is_power_record(name: str, universal_power_file: bool) -> bool:
    return universal_power_file or POWER_NAME.fullmatch(name) is not None


def cpp_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def format_table(codes: list[dict[str, object]]) -> str:
    lines = [
        MARKER,
        "enum class ExtraIrKind : uint8_t { Raw, NEC, NECext, Samsung, Sony, RC5, RC6, Panasonic, Pioneer, RCA };",
        "struct ExtraIrCode {",
        "  const char *label;",
        "  ExtraIrKind kind;",
        "  uint32_t address;",
        "  uint32_t command;",
        "  uint16_t frequency;",
        "  uint16_t bits;",
        "  uint16_t length;",
        "  const uint32_t *raw;",
        "  bool repeatTwice;",
        "};",
        "",
    ]
    for index, code in enumerate(codes):
        timings = code["data"]
        if timings:
            lines.append(f"const uint32_t irExtraRaw{index:03d}[] = {{")
            for start in range(0, len(timings), 12):
                lines.append("  " + ", ".join(str(value) for value in timings[start : start + 12]) + ",")
            lines.extend(["};", ""])

    lines.append("const ExtraIrCode extraIrCodes[] = {")
    for code in codes:
        raw_name = f"irExtraRaw{code['index']:03d}" if code["kind"] == "Raw" else "nullptr"
        lines.append(
            "  {"
            f"{cpp_string(str(code['label']))}, ExtraIrKind::{code['kind']}, "
            f"{code['address']}UL, {code['command']}UL, {code['frequency']}, "
            f"{code['bits']}, {code['length']}, {raw_name}, "
            f"{'true' if code['repeat_twice'] else 'false'}"
            "},"
        )
    lines.extend([
        "};",
        "const uint16_t numExtraIrCodes = sizeof(extraIrCodes) / sizeof(extraIrCodes[0]);",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--restore-from", type=Path)
    args = parser.parse_args()

    codes: list[dict[str, object]] = []
    invalid_files: list[str] = []
    restored_files: list[str] = []
    counts: Counter[str] = Counter()
    for folder in SOURCE_DIRS:
        source_root = ROOT / "src" / folder
        for path in sorted(source_root.rglob("*.ir")):
            entries = parse_file(path)
            if entries is None:
                if args.restore_from is not None:
                    source = args.restore_from / path.relative_to(ROOT / "src")
                    source_entries = parse_file(source)
                    if source_entries is not None:
                        if not args.dry_run:
                            shutil.copyfile(source, path)
                        entries = source_entries
                        restored_files.append(path.relative_to(ROOT).as_posix())
                    else:
                        invalid_files.append(path.relative_to(ROOT).as_posix())
                        continue
                else:
                    invalid_files.append(path.relative_to(ROOT).as_posix())
                    continue
            is_universal_power_file = path.name == "UNIVERSAL_POWER_OFF_DEVICES.ir"
            for entry in entries:
                name = str(entry.get("name", ""))
                if not is_power_record(name, is_universal_power_file):
                    continue
                entry_type = str(entry.get("type", ""))
                relative = path.relative_to(ROOT / "src").as_posix()
                record: dict[str, object] = {
                    "label": f"{relative}:{name}",
                    "address": 0,
                    "command": 0,
                    "frequency": 38000,
                    "bits": 0,
                    "length": 0,
                    "data": [],
                    "repeat_twice": folder == "Projectors",
                }
                if entry_type == "raw":
                    timings = entry.get("data")
                    if not timings:
                        counts["skipped:raw-without-data"] += 1
                        continue
                    record.update(
                        kind="Raw",
                        frequency=int(str(entry.get("frequency", "38000"))),
                        length=len(timings),
                        data=timings,
                    )
                elif entry_type == "parsed":
                    protocol = str(entry.get("protocol", ""))
                    if protocol not in PROTOCOLS:
                        counts[f"skipped:protocol:{protocol}"] += 1
                        continue
                    kind, bits = PROTOCOLS[protocol]
                    address = parse_value(str(entry.get("address", "00 00 00 00")))
                    command = parse_value(str(entry.get("command", "00 00 00 00")))
                    if kind == "Sony":
                        bits = 20 if address > 0xFF or command > 0x7F else 15 if address > 0x1F else 12
                    elif kind == "RC5":
                        bits = 13 if command > 0x3F else 12
                    record.update(kind=kind, address=address, command=command, bits=bits)
                else:
                    counts[f"skipped:type:{entry_type}"] += 1
                    continue
                record["index"] = len(codes)
                codes.append(record)
                counts[f"added:{folder}:{record['kind']}"] += 1

    header = HEADER.read_text(encoding="utf-8")
    base = header.split(MARKER, 1)[0].rstrip() + "\n\n"
    generated = base + format_table(codes)
    if not args.dry_run:
        HEADER.write_text(generated, encoding="utf-8")

    print(f"Codes added after legacy index 505: {len(codes)}")
    print(f"Source files restored: {len(restored_files)}")
    for key, count in sorted(counts.items()):
        print(f"{key}: {count}")
    print(f"Unreadable/non-IR .ir files skipped: {len(invalid_files)}")
    for path in invalid_files:
        print(f"  {path}")
    if args.dry_run:
        print("Dry run; header not modified.")


if __name__ == "__main__":
    main()
