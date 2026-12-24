"""从指定版本的课标 PDF 编译内部教学用最低词汇等级表。需要 Poppler pdftotext。"""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
LEVELS = ("primary", "junior", "senior_required", "senior_elective")
WORD = re.compile(r"[a-zé][a-zé.'-]*(?: [a-zé][a-zé.'-]*)*")


@dataclass(frozen=True)
class Entry:
    word: str
    aliases: tuple[str, ...] = ()
    stars: int = 0


def parse_entry(cell: str) -> Entry:
    """斜线两侧同列为一个课标条目，保留所有独立写法，不拆多词条目。"""
    raw = " ".join(cell.lower().replace("’", "'").split())
    stars = len(raw) - len(raw.rstrip("*"))
    raw = raw.rstrip("*").strip()
    head, left, note = raw.partition("(")
    forms = re.split(r"\s*/\s*", head.strip())
    if left:
        if not note.endswith(")"):
            raise ValueError(cell)
        note = note[:-1].strip()
        if not head.endswith(" "):  # toward(s)
            forms.append(head + note)
        elif note == "to":  # according (to)
            forms.append(head.strip() + " " + note)
        else:
            note = re.sub(r"^(?:pl\.|=)\s*", "", note)
            forms.extend(re.split(r"\s*(?:[,/]\s*(?:ame )?|\bame )", note))
    forms = list(dict.fromkeys(x.strip() for x in forms if x.strip()))
    if stars > 2 or not forms or any(not WORD.fullmatch(x) for x in forms):
        raise ValueError(cell)
    return Entry(forms[0], tuple(forms[1:]), stars)


def parse_columns(text: str, errors: list[str]) -> list[Entry]:
    entries = []
    headings = set()
    pending = {}
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(
            r"\s*(?:- \d+ -|\d+|│.*│|普通高中英语课程标准.*)\s*", line
        ):
            continue
        cells = re.split(r" {2,}", line.strip())
        if len(cells) > 2:
            errors.append(line)
            continue
        for column, cell in enumerate(cells):
            # 每个大写字母标题只出现一次，第二个 I 是代词。
            if re.fullmatch("[A-Z]", cell) and cell not in headings:
                headings.add(cell)
                continue
            if column in pending:
                cell = pending.pop(column) + " " + cell
            if cell.count("(") > cell.count(")"):
                pending[column] = cell
                continue
            try:
                entries.append(parse_entry(cell))
            except ValueError:
                errors.append(cell)
    errors.extend(pending.values())
    return entries


def _between(text: str, start: str, end: str) -> str:
    _, found_start, rest = text.partition(start)
    content, found_end, _ = rest.partition(end)
    if not found_start or not found_end:
        raise ValueError(f"未找到课标章节边界 {start!r} 至 {end!r}")
    return content


def parse_geography(text: str, errors: list[str]) -> list[Entry]:
    """读取义教地名附表；词性列不作为词条，跨页末行保留完整国名。"""
    entries = []
    pending = ""
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"\s*- \d+ -\s*", line):
            continue
        for cell in re.split(r" {2,}", line.strip()):
            if cell in {"n.", "n., adj."}:
                continue
            if cell.endswith(" of"):
                pending = cell + " "
                continue
            try:
                entries.append(parse_entry(pending + cell))
            except ValueError:
                errors.append(pending + cell)
            pending = ""
    if pending:
        errors.append(pending)
    return entries


def parse_verbs(text: str, errors: list[str]) -> list[Entry]:
    verbs = []
    for line in text.splitlines():
        if not line.strip() or re.fullmatch(r"\s*- \d+ -\s*", line):
            continue
        columns = re.split(r" {2,}", line.strip())
        if len(columns) != 3:
            errors.append(line)
            continue
        # 去除原表消歧注释、音标，保留 be 的现在式及并列变体。
        raw = re.sub(r"/[^/ ]+/|\((?:fix at top|position)\)|—", "", line).lower()
        forms = list(dict.fromkeys(re.findall("[a-z]+", raw)))
        if not forms or re.search(r"[^a-z\s,()/]", raw):
            errors.append(line)
        else:
            verbs.append(Entry(forms[0], tuple(forms[1:])))
    return verbs


def compile_levels(
    primary: list[Entry],
    junior: list[Entry],
    senior: list[Entry],
    calendar: list[Entry],
    verbs: list[Entry],
    geography: tuple[Entry, ...] = (),
):
    # 先确定各表本词的级别。过去式可能也是独立词头（如 found），不把两个词族串联。
    entries = {}
    lookup = {}

    def add(entry: Entry, level: str):
        word = entry.word
        forms = (word, *entry.aliases)
        for form in forms:
            if form not in lookup or LEVELS.index(level) < LEVELS.index(lookup[form]):
                lookup[form] = level
        entries.setdefault(word, set()).update(entry.aliases)

    for item in primary:
        add(item, "primary")
    for item in junior:
        add(item, "primary" if item.stars else "junior")
    # 五月 May 与情态动词 may 同形，月份不能决定 might 的等级。
    base_levels = lookup.copy()
    for item in verbs:
        add(item, base_levels.get(item.word, "junior"))
    for item in calendar:
        add(item, "primary")
    for item in geography:
        add(item, "junior")
    compulsory = set(lookup)
    differences = []
    for item in sorted(senior, key=lambda e: e.stars):
        # 高中词头可能正是义教别名（television），反向排列的别名也要补全。
        forms = (item.word, *item.aliases)
        known = [lookup[f] for f in forms if f in lookup]
        if not item.stars and not compulsory.intersection(forms):
            differences.append(item.word)
        level = min([LEVELS[1 + item.stars], *known], key=LEVELS.index)
        add(item, level)
    return lookup, entries, sorted(differences)


def build(compulsory: str, high: str):
    errors = []
    # 先切到附录正文，避开目录中的同名页码。
    compulsory = compulsory.split("Level 2 Vocabulary List", 1)[-1]
    primary = parse_columns(_between(compulsory, "- 110 -", "- 117 -"), errors)
    junior = parse_columns(_between(compulsory, "- 118 -", "- 137 -"), errors)
    senior = parse_columns(_between(high, "供教学参考。", "主要国家名称"), errors)
    numbers = _between(compulsory, "Ordinal numbers", "- 138 -")
    dates = _between(
        compulsory,
        "Days of the week",
        "Selected Geographical Terms and Related Information",
    )
    supplements = parse_columns(numbers + "\n" + dates, errors)
    verbs = parse_verbs(_between(compulsory, "Past participle", "- 143 -"), errors)
    geography = parse_geography(
        _between(
            compulsory,
            "Selected Geographical Terms and Related Information",
            "Abbreviations of Selected Key Organisations",
        ),
        errors,
    )
    lookup, entries, differences = compile_levels(
        primary, junior, senior, supplements, verbs, tuple(geography)
    )
    primary_set = {e.word for e in primary}
    starred = {e.word for e in junior if e.stars}
    report = {
        "main_lists": {
            name: {"actual": len(rows), "declared": target, "delta": len(rows) - target}
            for name, rows, target in (
                ("primary", primary, 505),
                ("junior_inclusive", junior, 1600),
                ("senior_inclusive", senior, 3000),
            )
        },
        "junior_starred": len(starred),
        "primary_missing_star": sorted(primary_set - starred),
        "starred_only": sorted(starred - primary_set),
        "senior_star_delta": {
            n: sum(e.stars == n for e in senior) - expected
            for n, expected in enumerate((1500, 500, 1000))
        },
        "senior_star_counts": dict(Counter(e.stars for e in senior)),
        "numbers_and_calendar": len(supplements),
        "irregular_verbs": len(verbs),
        "geographical_entries": len(geography),
        "senior_unstarred_only_count": len(differences),
        "senior_unstarred_only": differences,
        "notes": [
            "按主表条目计数，标题与附表不计入，括号、斜线变体及同栏续行不另算一条。",
            "二级主表优先于三级星号；高中按实际星号保留，不按声明比例调整。",
            "共用数字、月份和星期按最低适用等级计入小学，不规则形式随原形，地名附表补入初中。",
            "高中无星差集按义教主表、附表及别名匹配后计算；词头及别名分开统计。",
        ],
        "headwords": dict(Counter(lookup[k] for k in entries)),
        "including_aliases": dict(Counter(lookup.values())),
        "unparsed": errors,
    }
    return {
        "geographical": sorted({f for e in geography for f in (e.word, *e.aliases)}),
        "levels": dict(sorted(lookup.items())),
        "aliases": {k: sorted(v) for k, v in sorted(entries.items()) if v},
    }, report


def extract(path: Path) -> str:
    return subprocess.run(
        ["pdftotext", "-layout", str(path), "-"],
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-dir", type=Path, default=ROOT / ".runtime/sources/english-curriculum"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "backend/app/data/english/curriculum_levels.json",
    )
    args = parser.parse_args()
    data, report = build(
        extract(args.source_dir / "compulsory_2022_cnec_en.pdf"),
        extract(args.source_dir / "senior_high_2020_vocab.pdf"),
    )
    sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if report["unparsed"] or not all(report["headwords"].get(k) for k in LEVELS):
        raise SystemExit("课标解析不完整，未写入词表")
    args.output.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
