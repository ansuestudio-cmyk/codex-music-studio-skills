# 预设试奏、配平与输出检查

## 已选定音色，需要全曲单轨

先用短乐句试听。确定音色后，用[按组导出](../../daw-arrange/references/layout.md)的 `--parts` 取得每层临时单通道 MIDI。选定支持实际演奏的本机音源时运行 `python -IB scripts/audition.py stem 预设ID --midi parts/part-001-01.mid --out 钢琴整轨`。合成器自制补丁用 `python -IB ../daw-synthesis/scripts/synth.py render 试调/recall.json --midi parts/part-002-01.mid --stem --out 主奏整轨`。未核实的音源在原宿主导出，不擅自换音源。

一层一个全曲 MIDI，保留首尾休止、同一速度图和控制。上限 600 秒，输出 `stem.wav` 为 44.1 kHz 立体声、32 位浮点、原始电平，统一以 MIDI 全长加 2.8 秒为准。核对各层的 frames、source_sha256、末尾余音和实际落拍。Pianoteq 可能在尾休前停止写入，工具仅在文件覆盖最后一次触键且末端安静时补齐休止。若超长截点后还有声音则拒绝写出。不能凭静音或帧数断定每个音都发声，要复听并确认同步。插件内部节拍效果、控制器映射和外部采样需另验。工作文件不改变原 Pattern 和用户推子。然后按[分轨混音](../../daw-mixer/references/produce.md)处理。

## 短句比较

按任务选用，命令相对 daw-audition 技能目录。

沿用本任务 [VST 盘点](../../daw-plugins/SKILL.md) 和 [个人规则](../../daw-arrange/SKILL.md)。复刻时先确认 AI 来源。按 [音源检索](../../daw-instruments/SKILL.md) 取得候选 ID。

- `python -IB scripts/audition.py preview ID1 ID2 --out 路径` 只读 NKS 原厂试听。可初筛 Nexus、Kontakt 等，不同乐句不可用于证明同样演奏时的相似度。
- `python -IB scripts/audition.py play ID1 ID2 --midi 片段.mid --out 路径` 给带 test 标记的预设试奏同一份短 MIDI。使用 PPQ、一个端口和一个通道，最长 30 秒。配对起止音，弯音、触后和 CC 放在同一路。移除 Program Change、Bank Select 和 SysEx。省略 MIDI 为多音钢琴冒烟测试，独奏弦乐、鼓和单音乐器另写代表乐句。
- 对照实际补丁确认力度、键位、动态映射和弯音范围。不同库映射不一致时，另做符合各库的等价演奏并说明差异。VST 试奏按速度图换算事件秒数，未传入宿主速度图。同步琶音、节拍延迟等回宿主确认。离线试奏不含宿主混音。Serum 2 试奏为本机版本的内存适配，须与宿主原生加载复核采样、宏和节拍同步。没支持的格式在目标宿主加载。
- 本机脚本使用 Python 3.13、NumPy、mido、FFmpeg，独立宿主使用本机 %LOCALAPPDATA%/FLStudioArrange/deps313 下的 Pedalboard、cbor2 和 Python 环境内的 zstandard。超时只结束自建试奏子进程。不要操作用户窗口。不要将商业库、厂商样本或插件二进制随技能分发。

## 如何读对比结果

输出 compare.wav、分段文件和 report.json。核对 `issues`、失败项、重复波形、削顶、缺音和尾音。退出码 2 表示已产出但有待核对项。MIDI 试奏预留 2.8 秒尾音，最后 25 ms 仍超过相对峰值 −40 dB 时提示复核，不能单凭此判断挂音。

对比文件末端淡出至多 25 ms。用 [FFmpeg loudnorm](https://ffmpeg.org/ffmpeg-filters.html#loudnorm) 读取输入 LUFS-I 与真峰值，全组以同一目标配平，每段只调整固定增益并复测 16 位输出。试听目标上限 −21 LUFS-I，按峰值预留约 1.2 dB，整组需要时一同降低。误差超过 0.3 LU 时可试一次不超过 3 dB 的固定增益校正，仅在输出误差下降且真峰值余量仍足时采用，仍超差则提示复核。这些是试听参数，不作为母带标准。[EBU Tech 3341 §2.3](https://tech.ebu.ch/docs/tech/tech3341.pdf) 使用 400 ms 门控块。有片段太短或未过门限时全组按 RMS 粗配平，报告写明原因。`audition.py --level rms` 可主动指定 RMS。短鼓点重点听瞬态和衰减，LUFS-I 接近也不能保证听感响度相同。
