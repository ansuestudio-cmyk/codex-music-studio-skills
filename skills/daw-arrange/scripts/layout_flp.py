"""Read-only checks on recognised FL note, playlist and insert records."""
from collections import Counter, defaultdict
import hashlib
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'daw-mixer/scripts'))
import inspect_flp as fl


def playlist(block, warnings):
    # Check every record, including when the total byte count fits both formats.
    options = []
    for width in (60, 32):
        if len(block) % width:
            continue
        records = [struct.unpack_from('<IHHIH4xH4xII', block, i) for i in range(0, len(block), width)]
        if records and all(row[1] == 20480 for row in records):
            options.append(records)
    if len(options) != 1:
        warnings.append('播放列表记录宽度或样式编号未知，请在宿主核查')
        return []
    result = []
    for start, base, item, length, reverse_row, flags, left, right in options[0]:
        if item <= base:  # Audio clips and automation clips are not Pattern placements.
            continue
        if flags != 64 or left not in (0, 0xBF800000, 0xFFFFFFFF):
            warnings.append(f'Pattern {item-base} 检查静音、起点偏移和裁剪')
        result.append(dict(pattern=item-base, start=start, length=length, row_id=reverse_row,
                           flags=flags, raw_offsets=[left, right]))
    return result


def records(data, warnings):
    notes, patterns, clips, routes = defaultdict(list), {}, [], {}
    current, insert, playlists = None, -1, 0
    for tag, block in fl.events(data):
        if tag == 65:
            current = fl.uint(block)
        elif tag == 193 and current is not None:
            patterns[current] = fl.wide(block)
        elif tag == 224 and block:
            if current is None or len(block) % 24:
                warnings.append('未识别的音符块')
                continue
            for tick, rack, length, key, vel in struct.iter_unpack('<I2xHIH7xB2x', block):
                notes[rack].append((current, tick, length, key, vel))
        elif tag == 233 and block:
            playlists += 1
            clips.extend(playlist(block, warnings))
        elif tag == 236:
            insert += 1
        elif tag == 235 and insert >= 0:
            routes[insert] = block
    if playlists > 1:
        raise ValueError('存在多个非空播放列表，请在宿主逐个 Arrangement 检查')
    return notes, patterns, clips, routes


def check_notes(name, expected, actual, src_ppq, dst_ppq, issues, warnings):
    # Integer cross products avoid tolerating a cumulative rounding drift.
    def scale(notes, factor):
        return Counter((start*factor, length*factor, key) for start, length, key, _ in notes)
    src = scale(expected, dst_ppq)
    dst = scale((n[1:] for n in actual), src_ppq)
    if src != dst:
        missing, extra = src-dst, dst-src
        first = min(missing.keys() | extra.keys())
        issues.append(f'{name} 音高、起点或时值不符，缺 {missing.total()}，多 {extra.total()}，'
                      f'最早在源 tick {first[0]/dst_ppq:g} 键 {first[2]}')
    elif (any(n[-1] == 0 for n in actual) or
          len({n[-1] for n in expected}) > 1 and len({n[-1] for n in actual}) == 1):
        warnings.append(f'{name} 检测到力度归零或起伏消失，核对导入和乐器响应')


def check_mixer(assignments, labels, routes, issues, warnings):
    # Some builds include a leading "current insert". Use one consistent offset.
    shifts = [d for d in (0, 1) if all(labels.get(idx+d) == name for idx, name, _ in assignments)]
    if len(shifts) != 1:
        issues.append('未找到与通道逐一同名的独立 Mixer 插入轨，请核实命名和编号')
        return
    shift = shifts[0]
    positions = [idx for idx, _, _ in assignments]
    if positions != sorted(set(positions)):
        issues.append('Mixer 插入轨未按方案顺序独立排列')
    targets = defaultdict(list)
    for idx, label in labels.items():
        targets[label.casefold()].append(idx-shift)
    # Flags alone cannot distinguish sidechain-only sends from audible dry paths.
    owned = {idx: name for idx, name, _ in assignments}
    for bus in dict.fromkeys(bus for _, _, bus in assignments if bus):
        ids = targets[bus.casefold()]
        if len(ids) != 1 or ids[0] <= 0 or labels[ids[0]+shift] != bus:
            issues.append(f'叠层总线缺失或重名 {bus}')
            continue
        owned[ids[0]] = bus
    for idx, name, bus in assignments:
        if len(targets[name.casefold()]) != 1:
            issues.append(f'{name} Mixer 插入轨重名')
        if not bus:
            continue
        ids = targets[bus.casefold()]
        if len(ids) != 1 or ids[0] not in owned:
            continue
        sends = routes.get(idx+shift, b'')
        if len(sends) <= ids[0] or not sends[ids[0]] or sends[0]:
            warnings.append(f'{name} 须核实送到 {bus} 且无重复直达 Master')
    intended = {idx: bus for idx, _, bus in assignments}
    for idx, name in owned.items():
        sends = routes.get(idx+shift, b'')
        if not any(sends):
            warnings.append(f'{name} 未识别到输出发送，检查静音、路由与实际发声')
        for dst, target in owned.items():
            if dst < len(sends) and sends[dst] and intended.get(idx) != target:
                warnings.append(f'{name} 另有发送到 {target}，检查侧链与重复干声')


def verify(path, plan, expected):
    info = fl.read(path, layout=True)
    data = Path(path).read_bytes()
    if info['sha256'] != hashlib.sha256(data).hexdigest():
        raise ValueError('核对期间 FLP 已变化，请保存后重试')
    ppq = fl.uint(data[12:14])
    if not ppq:
        raise ValueError('工程 PPQ 无效')
    issues, warnings = [], list(info['warnings'])
    notes, names, clips, routes = records(data, warnings)
    by_label = defaultdict(list)
    for ch in info['channels']:
        by_label[ch['label'].strip()].append(ch)
    found, used_ids, used_patterns, rows, assignments = [], set(), set(), [], []
    for group in plan['groups']:
        name, ids = group['pattern'], set()
        for voice in group['channels']:
            label = voice['name']
            if len(by_label[label]) != 1:
                issues.append(f'{label} 机架通道缺失或重名')
                continue
            ch = by_label[label][0]
            if ch['instrument'].strip().casefold() != voice['plugin'].casefold():
                issues.append(f"{label} 音源与计划不符，读到 {ch['instrument']}")
            idx = ch.get('insert')
            if not idx or idx < 0:
                issues.append(f'{label} 未识别到独立 Mixer 插入轨')
            else:
                assignments.append((idx, label, group['bus']))
            rack = ch['channel_id']
            used_ids.add(rack)
            actual = notes.get(rack, [])
            ids.update(n[0] for n in actual)
            check_notes(label, expected[label], actual, plan['ppq'], ppq, issues, warnings)
        if len(ids) != 1:
            issues.append(f'{name} 应占一个 Pattern，检测到 {sorted(ids)}')
            continue
        pat = next(iter(ids))
        if names.get(pat) != name:
            issues.append(f'{name} Pattern {pat} 名称不符，读到 {names.get(pat)!r}')
        if pat in used_patterns:
            issues.append(f'{name} 与另一组挤在同一个 Pattern {pat}')
        used_patterns.add(pat)
        places = [row for row in clips if row['pattern'] == pat]
        found.append(dict(group=name, pattern_id=pat, saved_name=names.get(pat), placements=places))
        if len(places) != 1:
            issues.append(f'{name} 播放列表应只放一次，检测到 {len(places)} 次')
            continue
        item = places[0]
        if item['row_id'] in rows:
            issues.append(f'{name} 与另一组共用播放列表行')
        elif rows and item['row_id'] > rows[-1]:
            issues.append(f'{name} 播放列表行顺序与方案不符')
        rows.append(item['row_id'])
        if item['start'] or item['length']*plan['ppq'] < group['length_ticks']*ppq:
            issues.append(f'{name} 未从曲首完整铺至曲尾')
        elif item['length']*plan['ppq'] > group['length_ticks']*ppq:
            warnings.append(f'{name} 超出原谱时长，检查循环和尾部休止')
    if set(notes) - used_ids:
        issues.append(f'未列入方案的有音符通道 {sorted(set(notes)-used_ids)}')
    if any(c['pattern'] not in used_patterns for c in clips):
        warnings.append('存在额外的 Pattern 放置，检查是否为独立控制事件或重复声部')
    if assignments:
        check_mixer(assignments, info['insert_labels'], routes, issues, warnings)
    return dict(sha256=info['sha256'], version=info['version'], ppq=ppq, groups=found,
                inserts=info['insert_labels'], issues=issues, warnings=warnings,
                result='review' if issues or warnings else 'recognized_layout_consistent',
                scope='仅核对已识别的静态音符位置、时值、键号、分组、放置及插入轨线索。'
                      '宿主重开后仍须核对真实预设、力度、CC、节拍图、片段裁剪与循环、静音、发送量和实际发声。')
