"""Find candidate orchestral FLPs and flag parts to audition. Never loads plug-ins or writes projects."""
import argparse
from collections import Counter
from pathlib import Path
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "daw-mixer/scripts"))
import inspect_flp as fl
from prefs import emit, key

ORCHESTRA = re.compile(r"交响|管弦|乐团|orchestr|symphon", re.I)
IGNORE = re.compile(r"overwritten at|autosav|自动保存|备份|^backup[s]?$", re.I)


def candidates(folder):
    """Look at a project root and two levels below it, skipping backup folders and links."""
    if not folder.is_dir():
        raise ValueError("未找到工程目录，请用 --root 指明本机的工程或模板目录")
    dirs = [folder]
    files = []
    for _ in range(3):
        next_dirs = []
        for parent in dirs:
            for p in parent.iterdir():
                if (p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                        or IGNORE.search(p.name) or p.name.startswith(".")):
                    continue
                if p.is_dir():
                    next_dirs.append(p)
                elif p.suffix.lower() == ".flp" and ORCHESTRA.search(
                        str(Path(folder.name) / p.relative_to(folder))):
                    files.append(str(p))
        dirs = next_dirs
    return sorted(files, key=str.casefold)


def review(data):
    labels = data["insert_labels"]
    assigned = set()
    rows = []
    checks = []
    for c in data["channels"]:
        ins = c.get("insert")
        dest = labels.get(ins, "")
        src = c["label"].strip()
        inst = c["instrument"]
        row = dict(channel=c["channel_id"], part=src, plugin=inst, insert=ins, destination=dest)
        rows.append(row)
        if inst in ("MIDI Out", "Automation") or (inst == "Sampler" and not c.get("sample")):
            continue
        if ins is not None:
            assigned.add(ins)
        reasons = []
        if not src or key(src) == key(inst):
            reasons.append("仅有插件名或未标声部")
        if ins is None or ins <= 0:
            reasons.append("核实直出、占位或多输出")
        elif not dest:
            reasons.append("未识别目标轨名")
        elif key(src) != key(dest):
            reasons.append("名称不同，请核对实际发声与目标")
        if reasons:
            checks.append(dict(row, review=reasons))
    return dict(path=data["path"], version=data["version"], sha256=data["sha256"],
                plugins=Counter(r["plugin"] for r in rows), channels=len(rows),
                review=checks,
                other_named_inserts={i: label for i, label in labels.items() if i not in assigned},
                existing_data=data["nonempty_events"],
                mixer_effects=Counter(fx["effect"] for fx in data["effects"]),
                fader_items={k: len(data[k]) for k in ("fader_links", "fader_events", "fader_initializations")},
                warnings=data["warnings"], parts=rows,
                scope="静态线索。名称差异可能是简称、翻译或乐器组。其他命名轨可能是总线、返回或多输出。实际补丁、发送、出声和走带须在宿主验证。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    find = sub.add_parser("find")
    find.add_argument("--root", type=Path, default=Path.home() / "Documents/Image-Line/FL Studio/Projects")
    check = sub.add_parser("inspect")
    check.add_argument("path", type=Path)
    check.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    if args.action == "find":
        emit(dict(root=str(args.root), candidates=candidates(args.root), scope="仅按文件名和目录名筛选。其他候选用 inspect 指定路径。"))
        return
    if args.path.suffix.lower() != ".flp":
        raise ValueError("静态检查仅支持 FLP，其他格式请使用对应宿主核实")
    info = review(fl.read(args.path, layout=True))
    if args.summary:
        del info["parts"]
    emit(info)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, IndexError, struct.error) as err:
        emit({"error": str(err)})
        sys.exit(1)
