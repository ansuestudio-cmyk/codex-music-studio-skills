# 按声部检索和试奏音源

按任务选用，命令相对 daw-instruments 技能目录。

```powershell
python -IB scripts/bank.py status
python -IB scripts/bank.py find piano --limit 3
python -IB scripts/bank.py find guitar --role acoustic --limit 4
python -IB scripts/bank.py find strings --role cello --limit 5
python -IB scripts/bank.py find synth --style K-Pop --role pluck --limit 4
python -IB scripts/bank.py find any --host kontakt --text "Picked Acoustic" --format nksn --preview
```

移动、新增、找不到预设或 `roots_changed` 为真时跑 `scan`。可在偏好目录的 roots.json 覆盖 status 中的库根目录。若有 `unreadable`，说明扫描覆盖不到哪些目录。`retagged_in_memory` 表示仅在内存重算旧索引的角色标签，下次扫描会保存新版标签。

同一乐句先听最接近的少数候选，差得远就换发声方式或库，不按文件列表顺序轮流堆插件。每个 host 单独限量。先列库名或预设名包含风格字样的候选，`--strict-style` 仅保留这些候选。`style_match=false` 只表示名称未命中。默认只列该乐器相关偏好，`--style` 可筛风格，`--all-rules` 展开。`--text` 的每个词都要命中库名、预设名或随附标签，同档优先完整名称。没给文本时同档尽量列出不同库。以上只决定检索顺序。

`--role` 识别 lead、pad、bass、arp、pluck、solo、ensemble、acoustic、electric 及部分中文别名。标签是名称线索，不能从“Violin”推断独奏。按 `get ID ...` 核对真实路径。查不到时放宽到 any 和原文。下列产品仅作试奏起点，按用户确认的偏好、声部任务和实听取舍。

- 钢琴先试 [Pianoteq 9](https://www.modartt.com/pianoteq_overview)，与 Kontakt [Claire](https://www.native-instruments.com/products/claire) 等比较。检查强弱层、踏板、连击及旋律穿透力。不能把旧工程的某台琴固定给所有曲风。
- 吉他分清电箱、尼龙、钢弦、清音电吉他和失真电吉他。[Picked Acoustic](https://www.native-instruments.com/products/session-guitarist-picked-acoustic) 或 [Electric Mint](https://www.native-instruments.com/products/session-guitarist-electric-mint) 要区别旋律与节奏型。用 Ample 或 Shreddage 等交叉比较，按把位、可弹跨度、拨片、扫弦方向、换弦及闷音写。干 DI 才按需要接音箱。避免重复音箱处理。
- 弦乐先看独奏还是分部。比较维也纳 Solo 与 Kontakt 独奏库，或 [Duality](https://www.vsl.co.at/instruments/synchron/duality-strings) 与 Cinematic Studio Strings。写实弦乐检查连奏、短弓起音、换弓、动态和空间底色。先实测并补偿采样起音。保留有意义的表情错位，按具体库确认 CC 和键位。syvolume 是库容器。旧工程另存的本地 vstpreset 只作候选。
- 流行电子优先搜 [Nexus](https://refx.com/nexus/) 风格扩展，同时筛 [Serum 2](https://xferrecords.com/products/serum-2)、Spire 等。先找相近包络、振荡源和空间，再按 A/B 调整。不要把原生 fxp 改扩展名当 VST3 状态。鼓按声部核对音头、基音走向、主体、尾长、力度和空间。电子鼓可混合采样与合成，真鼓优先试含力度和轮换的鼓库，避免把开闭镲和串音认错。

按 [试听](../../daw-audition/SKILL.md) 验证。先写清音色在这几小节要解决什么，例如“副歌副旋律填补主唱停顿，起音清楚，尾音不盖住下一句”。从实际乐句选强弱、连奏或密集处，同一演奏、相近响度对比候选，再放回编曲听衔接。各库需要不同奏法控制时保留同一谱面，分别适配并记下差异。列出选择依据和未验证项。音源失败时先按[原音源报错](../SKILL.md#原音源报错)一节修复，未经用户确认不得换库。
