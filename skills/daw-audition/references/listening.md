# 听辨、定位与改一项复测

只需配平时仍用 compare.py。听哪里不对、听第二遍副歌、比音色、辨噪声时按问题选下面的步骤。使用本机 Python、NumPy、SciPy、mido、FFmpeg 和 ffprobe。路径相对本技能，实际在用户指定工作目录调用脚本的绝对路径。所有输出使用新目录。

## 一次最短闭环

```powershell
python -IB scripts/listen_demo.py --out example
python -IB scripts/listen.py prepare example/plan.json --out trial
```

1. 只把 trial/audio 里的匿名声音交给听者。先连续听 context-1-matched.wav、context-2-matched.wav，问“第二段与第一段相比，哪个位置、哪层声音、哪个方向变了？允许完全相同或无法判断”。再把同顺序的 original 送入，确认真实动态和音量。**初听要真正收到音频**。在支持工具音频输入的会话中，用 `audio('data:audio/wav;base64,' + base64)` 或 `await nodeRepl.emitAudio(dataUrl)`。例如在 functions.exec 里读取本地短 WAV，路径改成可信本地绝对路径。

```javascript
const r = await tools.exec_command({cmd:"[Convert]::ToBase64String([IO.File]::ReadAllBytes('D:/work/trial/audio/context-1-matched.wav'))",max_output_tokens:1500000})
if (r.exit_code === 0 && r.output.trim().startsWith('UklG')) audio('data:audio/wav;base64,' + r.output.trim())
```

2. 接收结果应有可听声音和实际范围。若省略、截断、过长或播放器不支持浮点 WAV，先在工作目录将试听副本用 FFmpeg 转为 PCM16，拆成 3–6 秒重发，按需进一步缩短。保留原始电平与双声道，若传输折叠为单声道则明确记录，不能据此评价宽度。长对话重新送关键原音。只收到路径、图表或报告时写 `{"received":false}`，继续客观分析，不填听感。
3. 从 trial/first.template.json 另存 first.json。给独立听者时不提供文件身份、答案、题目顺序线索或量测。先保存，禁止读报告后改初听。每条听感给实际时间、候选、方向、替代解释、把握和未决项。下例只是字段格式。order 使用实际播放的匿名上下文编号，方向以**听到的第二段减第一段**为准。加听相应 partNN 的干声、返回、缺轨版时另存第二轮，再读 private/mapping.json。不同代理票数不能作结论。

```json
{
  "received":true,"encoding":"PCM16 WAV 44100 Hz","mono":false,"range_s":[0,4.4],
  "order":["context-1","context-2"],"prior":"先前信息或无",
  "observations":[{"time":"选段内约 1 秒","role":"unknown","direction":"?",
    "heard":"此处填实际听到的细节","alternative":"可能由其他声部遮蔽",
    "confidence":"低","unknown":"不能确定奏法"}]
}
```

```powershell
python -IB scripts/listen.py analyze example/plan.json --out evidence
python -IB scripts/listen.py review first.json evidence/report.json --mapping trial/private/mapping.json --out review
```

明确已知 A、B 时可空置 order 并省略 --mapping。report.json 逐版记录原始事件，review.md 汇总中文表格，review.json 连同原始初听保留。方向 `+` 表示 B 更晚（snare）、交替反差更强（hat）、可听延续更长（bass）、整体更响（gain），`-` 反之。允许 same、unknown 和多个观察。review 会报告冲突，不替听者重写答案。先听几小节，再听争议拍及前后约半拍，再截几十毫秒瞬态，最后回上下文。要放慢就两版同速并保留原速计时。修改时保留原句，每轮只改一项并从同一起点重渲染，用新目录复跑，另记实际实验结果。

## 自己的方案

单版只要 `{"a":{"mix":"mix.wav"}}`。起止为原曲秒数，左闭右开。默认从零到文件末尾，单次至多 60 秒，长曲用有交叠的选段。路径相对 JSON 所在目录。每版支持 mix、stems、midi 以及分版 tempo 和 sections。下面是独立格式示例，可运行的文件由 listen_demo.py 创建。

```json
{
  "a":{"mix":"take1.wav","midi":"guide.mid","stems":{"snare":"s1.wav","bass":"b1.wav","strings":"v1.wav","room":{"path":"r1.wav","kind":"return"}}},
  "b":{"mix":"take2.wav","stems":{"snare":"s2.wav","bass":"b2.wav","strings":"v2.wav","room":{"path":"r2.wav","kind":"return"}}},
  "start":0,"end":8,
  "tempo":[{"time":0,"bpm":120,"bar":1,"beat":1,"numerator":4,"denominator":4}],
  "sections":[{"name":"副歌一","start":0,"end":4},{"name":"副歌二","start":4,"end":8}]
}
```

- WAV 保留输入采样率，其他格式解码到原始采样率浮点。只支持 8–192 kHz 单、双声道。试听副本为 44.1 kHz 双声道，单声道复制，原电平浮点，固定增益配平 PCM16。增益与真峰值在 private 复测。配平版不做相减或采样计时。短片全组退回 RMS。相同对照不触发旧试奏的重复加载警告。
- 有工程时间码时写 `export_delay_ms`（B 晚为正）和非空 `delay_evidence`，或将两版同轴公共原轨的角色填为顶层 `reference_stem`。分窗检查延时和漂移，只有证据明确才校正全局计时。没有参照不擅自吸附，逐击拉齐会消除真实律动。导出长度、声道、重采样、尾音和演奏不同会影响判断。逐样本相等只限同采样率同声道解码选段。空预测也可能是证据不足。
- 分轨必须共用时间轴和范围。优先提供真实干声、湿声、总混与静音目标后重新导出的 mix-minus。字符串默认为 original，其他 kind 可选 return、minus、reference、estimated。分离结果必须写 estimated，检查串音。明确线性相加时才允许在某版设置 `"subtract":["strings"],"linear_sum":true,"common_start":true,"unity_stems":true,"bus_processing":false`。有压缩、侧链、限幅或增益不明时直接重导。保留所有相对电平。
- 角色名用 snare、hat、bass、kick 时优先测对应轨。音频起音按局部包络，交替反差比较奇偶次事件的中位电平差。低音分轨测相对能量延续及下降区间，混音比较多门限低频活跃总时长。后者受底鼓、休止与配器影响。频带只是启发式候选。查看 events、predictions、alignment、overview 及有两条低频分轨时的 overlap。音高中间轨迹只作周期候选。没有可靠图时拍位留空，段落只给复听点。按[节拍与段落](../../daw-arrange/references/listening_score.md)查 MIDI 触发和速度变化。不要反推唯一键号、力度、门长、型号或预设。
- **低音变短**时运行 `python -IB scripts/bass_lab.py --out lab`。依次在 0、2.8、5.6、8.4 秒对比原句、只缩 MIDI 门长、只缩释放、只让底鼓包络触发闪避。先听 matched.wav 再听 original.wav。分别分析 gate.json、release.json 和 duck.json，看原始 MIDI、低音包络、底鼓重叠。闪避能造成假起音。没有分轨就保留歧义。
- **AI 生成噪声**。noise 中的持续高频平坦段只作定位。对照安静空隙、换弓、镲片、湿声尾部和重复乐句，区分噪声床与真实短促擦弦。先用干净原乐器、正确分部和奏法重奏。无明确意图不加 Noise 振荡器、嘶声样本或补偿性高频。不要把整个乐队或弦乐高频滤掉。若刻意保留才设置 `noise_policy` 为 intentional，单音试调需在[合成方案](../../daw-synthesis/references/design.md)中单独指定。程序不会自动改写音频，也不鉴定生成来源。
- 未实际运行的仪表不要写进证据。建议先侧重一处可重做的实验。通用多声部转谱、自动分轨、完美复刻任意补丁及全曲走带不在这些命令的验证范围内。
