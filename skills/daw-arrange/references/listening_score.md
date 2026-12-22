# 按同一拍对照录音与 MIDI

先按[试听技能](../../daw-audition/SKILL.md)保留初听记录。把下例中的文件名、拍号、时间和分部换成本曲已核实的值，在本次目录保存为方案，运行 `python -IB ../daw-audition/scripts/listen.py analyze 方案.json --out 新证据目录`。脚本相对 daw-arrange，运行时填绝对脚本路径。音频和 MIDI 文件路径相对方案。

```json
{
  "a": {
    "mix": "mix.wav",
    "midi": "score.mid",
    "midi_parts": [
      {"name": "主线", "track": 1, "route": "0:1"},
      {"name": "应答", "track": 2, "route": "0:2"}
    ],
    "midi_lead": "主线"
  },
  "tempo": [
    {"time": 0, "bar": 0, "beat": 4, "numerator": 4, "denominator": 4, "bpm": 120},
    {"time": 4.5, "bpm": 100}
  ],
  "sections": [
    {"name": "主歌", "start": 0.5, "end": 2.5},
    {"name": "副歌一", "start": 2.5, "end": 4.5},
    {"name": "副歌二", "start": 4.5, "end": 6.9}
  ]
}
```

示例为 480 PPQ 时，在 `a` 内另加 `"pickup_ticks": 480` 标出弱起。B 版用 `b`，各自提供 MIDI。缺谱时删掉 MIDI 相关字段，脚本不从音频猜键号或控制。版本内提供的 `tempo`、`sections` 优先于公共项。

- 时间以原文件开头为零，起点包含、终点不含。每分钟的速度单位为四分音符，拍位单位按拍号分母计算，6/8 的第 4 拍指第 4 个八分音符。第 0 小节为弱起。首点和变拍处写明时间、拍号、小节和拍位，同拍号变速可以只写时间和速度。缺定位信息时留空。未知节拍图时省略 `tempo`，有同步 MIDI 且起点写了拍号和速度时按文件定位到谱尾。MIDI 文件开头对应原曲的非负秒数用 `midi_offset` 指定，默认 0。两份时间信息冲突时复查导出和整体延时，切勿逐击拉齐。
- MIDI 限同步 PPQ 文件。先用 [score.py](../scripts/score.py) 查轨号与端口，`midi_parts` 沿用[分部映射](writing.md)的 `parts`。有鼓键或奏法开关时按实际键位筛选。未指定分部则按文件轨号和端口通道分开。事件记录触键秒数、松键秒数、力度、跨界状态及原 tick。CC 另列。实际响度、奏法、延音和音频重音另听，需查踏板与动态时运行 [performance.py](../scripts/performance.py)。
- 段落优先按已核实的 `sections`，未给时将 MIDI marker 到下一标记或谱尾作为候选，请先确认其含义。只比较选区内相邻且完整的段落，观察 `parts` 的段内相对 tick、相对半音、峰值触键力度及空拍，`comparisons` 的进退、音序、时间偏差、整体移调、句首缩短与句尾变化。重叠或跨入的音不作单旋律音程分析。`midi_lead` 指明主线后，`response_candidates` 列主线休止内其他声部的首次起音，常规伴奏也会命中。
- 对照上例第 2、3 小节。先听两遍副歌各自的第 4 拍，核对应答是否赶在下一字前收住。若第 3 小节出现新应答，可只静音这一句再听，给出具体拍位和结果。用[律动](groove.md)验证时差与轻重，用[动机](motif.md)保留原句再试一个变体。收束感还要核对和声、重音和后一句，单凭末音变低或时值拉长无法确认。
