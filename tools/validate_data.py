#!/usr/bin/env python3
"""Validate published CAP manifest + per-exam JSON + audio/image refs."""
import argparse, collections, json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from update_exams import validate_exam, _exotic_count, clean

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--legacy-09", type=Path, help="old questions_data.json for regression comparison")
    ap.add_argument("--report", type=Path)
    args = ap.parse_args()
    root = args.root
    manifest = json.loads((root / "data/manifest.json").read_text(encoding="utf-8"))
    problems, flag_counts, total_q = [], collections.Counter(), 0
    by_year = collections.Counter()
    exams = {}
    for item in manifest["exams"]:
        p = root / item["path"]
        if not p.exists():
            problems.append(f"{item['id']}: missing {item['path']}"); continue
        exam = json.loads(p.read_text(encoding="utf-8"))
        exams[exam["id"]] = exam
        by_year[exam["year"]] += 1
        total_q += len(exam["questions"])
        for prob in validate_exam(exam):
            problems.append(f"{exam['id']}: {prob}")
        if exam["categoryCode"] == "math" and not exam.get("referenceImage"):
            problems.append(f"{exam['id']}: missing referenceImage")
        if exam.get("referenceImage") and not (root / exam["referenceImage"]).exists():
            problems.append(f"{exam['id']}: missing {exam['referenceImage']}")
        for q in exam["questions"]:
            for f in q.get("qualityFlags", []):
                flag_counts[f] += 1
            for key in ("image", "groupImage", "audio", "audioIntro"):
                if q.get(key) and not (root / q[key]).exists():
                    problems.append(f"{exam['id']} Q{q['number']}: missing {q[key]}")
            # Display-quality checks (Gemini full-bank scan): text
            # students actually see must not contain extraction
            # garble, page-number/broadcast leakage, or a group
            # announcement whose passage never arrived. A crop image
            # hides the extracted question/options (letter buttons
            # only) and a groupImage hides the group stem, so only
            # visible fields are checked.
            fields = []
            if q.get("groupStem") and not q.get("groupImage"):
                fields.append(q["groupStem"])
            if not q.get("image"):
                fields.append(q.get("question", ""))
                fields += list(q.get("options", {}).values())
            if any(re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
                             r"\ue000-\uf8ff\ufffd]", v) for v in fields):
                problems.append(f"{exam['id']} Q{q['number']}: control/PUA garble in text")
            if not q.get("image"):
                for k, v in q.get("options", {}).items():
                    if re.search(r"\n\s*\d{1,2}\s*$", v) \
                            or re.search(r"播音(?:完畢|結束)", v) \
                            or re.search(r"\n\d{1,2}\s[\d,]+$", v):
                        problems.append(f"{exam['id']} Q{q['number']} opt_{k}: page/broadcast leakage")
                last_k = sorted(q.get("options", {}))[-1:] or [None]
                v = q.get("options", {}).get(last_k[0], "")
                if re.search(r"[。．.!！?？\u4e00-\u9fff]\s\d{1,2}$", v):
                    problems.append(f"{exam['id']} Q{q['number']} opt_{last_k[0]}: trailing page number")
                # Sidebar footnote gloss interleaved into visible
                # text must be covered by a crop (see _is_garbled).
                qparts = [q.get("question", "")] + \
                    list(q.get("options", {}).values())
                if any(re.search(r"\s\d\.[^\s]{1,14}[:：]", p)
                       or re.search(r"\s&\s*[\u4e00-\u9fff]|\s&\s*$", p)
                       for p in qparts):
                    problems.append(f"{exam['id']} Q{q['number']}: footnote gloss in text, no crop")
                if re.search(r"Ĵ|(?:^|\n)\s*ij\s+IJ\b",
                             q.get("question", "")):
                    problems.append(f"{exam['id']} Q{q['number']}: figure garble, no crop")
                if re.search(r"×\s*−\d+\s*[+\-−]\s*−\d+",
                             q.get("question", "")):
                    problems.append(f"{exam['id']} Q{q['number']}: absolute-value bars lost, no crop")
                if re.search(r"\)\d\s*[\u4e00-\u9fff]",
                             q.get("question", "")):
                    problems.append(f"{exam['id']} Q{q['number']}: flattened exponent in text")
            stem = q.get("groupStem", "")
            if re.search(r"\d{1,2}\s*[~～\-–—至]\s*\d{1,2}\s*題", stem) \
                    and len(stem) < 60 and not q.get("groupImage"):
                problems.append(f"{exam['id']} Q{q['number']}: group passage missing (no groupImage)")
            opts = q.get("options", {})
            if len(opts) >= 3 and not q.get("image"):
                last = clean(opts[sorted(opts)[-1]])
                others = [len(clean(opts[k])) for k in sorted(opts)[:-1]]
                if others and 0 < max(others) < 80 and len(last) > 120 \
                        and len(last) > 3 * max(others):
                    problems.append(f"{exam['id']} Q{q['number']}: last-option passage leakage, no crop")
            if not q.get("image") and _exotic_count(
                    q.get("question", "") + " " +
                    " ".join(opts.values())) >= 6:
                problems.append(f"{exam['id']} Q{q['number']}: exotic garble, no crop")
            if not q.get("groupImage") and _exotic_count(stem) >= 6:
                problems.append(f"{exam['id']} Q{q['number']}: exotic garble in groupStem, no groupImage")
    for y in manifest["years"]:
        if by_year[y] not in (5, 6):  # 109 has no official listening link
            problems.append(f"year {y}: {by_year[y]} exams not in (5, 6)")
    regression = None
    if args.legacy_09 and args.legacy_09.exists():
        legacy = json.loads(args.legacy_09.read_text(encoding="utf-8"))
        same = diff = 0; examples = []
        for old in legacy.get("exams", []):
            new = exams.get(old["id"])
            if not new:
                continue
            for oq, nq in zip(old["questions"], new["questions"]):
                if oq.get("answer") == nq.get("answer"):
                    same += 1
                else:
                    diff += 1
                    if len(examples) < 10:
                        examples.append({"id": old["id"], "q": oq["number"],
                                         "old": oq.get("answer"), "new": nq.get("answer")})
        regression = {"answersCompared": same + diff, "same": same, "different": diff,
                      "examples": examples}
        if diff:
            problems.append(f"legacy 09 answer regression: {diff} differ")
    report = {"years": manifest["years"], "exams": len(manifest["exams"]),
              "questions": total_q, "examsByYear": dict(by_year),
              "qualityFlags": dict(flag_counts), "problems": problems,
              "legacy09Regression": regression}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 2 if problems else 0

if __name__ == "__main__":
    raise SystemExit(main())
