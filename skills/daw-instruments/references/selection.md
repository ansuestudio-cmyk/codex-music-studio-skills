# 逐轨选音与工程验收

在用户指定的工作目录里操作。脚本路径相对 daw-instruments，运行时替换成绝对路径。方案与重开记录中的路径分别相对各自 JSON。只把最终工程、依赖和约定试听交给用户。候选、验收 MIDI、实验重导和校验文件留在工作目录。下面的值仅演示字段，实际操作用自己的测量和听辨结果。

## 先决定要听什么

```json
{
  "style": "chamber",
  "tracks": [{
    "name": "主钢琴", "family": "piano",
    "purpose": "主歌留住低音换和声时的弱起，副歌不挡主唱",
    "articulation": "classical"
  }, {
    "name": "低弦", "family": "strings", "role": "cello",
    "purpose": "第 9 小节第二拍接主唱，比较大提琴分部的起音与尾音",
    "articulation": "legato"
  }]
}
```

```powershell
python -IB scripts/selection.py recommend 需求.json --limit 3
python -IB scripts/selection.py inspect 交付工程.flp
```

1. 按[选音技能](../SKILL.md)读当前个人规则和库索引。每轨写 `family`、`purpose`、`articulation`。可选 `role` 和指定检索词 `query` 沿用 bank.py。用库里的原文搜奏法。默认每个优先音源先列奏法词命中，再列相同角色待查项，指定检索词则不放宽。VSL 的 syvolume 只是容器，须在实际播放器内核对可选分部、奏法和加载。名称筛选不会自动判断独奏、空间、音质、授权或是否已发声。
2. 用户明确指定具体补丁时把 `"required":{"plugin":"Kontakt 8","preset":"Classical Claire","instruction":"本次用户原话"}` 加在对应轨内。只有真实指令或批准的替换可写入，不得用自定偏好绕过对照。指定项查无结果时检查原始路径、别名和库内名称，优先修复，不要偷偷换别的钢琴。只指定乐器或厂牌时用 `purpose` 记录限制，筛选符合者并实听决定预设。
3. 按[试听步骤](../../daw-audition/SKILL.md)选同一段代表性乐句，分别适配演奏映射，等响度听强弱、连击、弓段与尾音，再按原电平放回全曲。记录是否实际听到、具体拍位、掩蔽和替代解释。AI 弦乐持续白噪声不列为要匹配的音色。未实际对比就保留未验证。首选库无法用时做[原音源排障](../SKILL.md#原音源报错)，记录证据，原音源替换需用户确认。

## 从制作工程直接导出

将需求扩充为交付方案。下例只展示钢琴，真实验收保留每个声部。先在实际制作工程逐轨核准选定的实例、预设和演奏法，再读取该次保存的通道状态。关 PRINT 和冻结辅助，确保乐器与总线都正常发声，保存后由此工程直接导出。使用 `seal` 时将交付工程和此次直出文件放在最终位置。

```json
{
  "project":"交付工程.flp", "preview":"同工程混音.wav", "style":"chamber", "prints_off":true,
  "tracks":[{
    "name":"主钢琴", "family":"piano", "purpose":"副歌不挡主唱", "articulation":"classical",
    "channel_id":0, "insert":1, "phrase":"第 9 小节至第 10 小节",
    "trials":[
      {"plugin":"Pianoteq 9","preset":"Grand","audio":"候选一.wav","heard":"弱起完整","in_mix":"换和声后尾音收得及时"},
      {"plugin":"Kontakt 8","preset":"Classical Claire","audio":"候选二.wav","heard":"高音较软","in_mix":"第二拍应答被挡"}
    ],
    "chosen":{
      "plugin":"Pianoteq 9","preset":"Grand","reason":"第 9 小节应答更清楚",
      "controls":"CC64 踏板，通道 1","routing":"1 → Keys → Master",
      "state_hash":"经宿主核对后由 inspect 读到的状态值"
    }
  }],
  "aux":[{"channel_id":1,"kind":"freeze","original":"主钢琴","purpose":"混音时减轻负载"}]
}
```

- `preview` 是同工程的直接预混输出。若母带处理就在工程内，则是该工程直接导出的最终版。独立母带另按[混音母带交付检查](../../daw-mixer/references/delivery.md)串联。校验用原采样率、同声道、同范围、无额外归一化的有符号 PCM 或浮点 WAV。
- `trials` 每项用实际短句 WAV，最长 60 秒。保留每个候选的音源和补丁全名、听到的特征与合奏表现。选定项必须在试奏中。没有明确指定补丁时，钢琴须比较 Pianoteq 与 Kontakt，弦乐须比较 VSL 与 Kontakt。确实无法加载某项时，在轨内用 `unavailable` 以 `pianoteq`、`kontakt` 或 `vsl` 为键写明修复和复测证据。仅有一个候选还要给 `no_alternative`。优先库均无法验证时不能自行换库。自制合成器等确无第二款可比时也写明具体原因。
- FLP 按 `inspect` 实际的 `channel_id`、`instrument`、`insert` 和 `state_hash` 填写。状态指纹来自已识别数据块，无法独自确认库内补丁。先按实际界面或可信宿主读回验证。其他宿主把轨道和插入编号映射到稳定的非负整数并保留映射依据。当前验证器每声部一个发声通道，跨通道、多输出和多部件实例需人工核对，不能虚构编号。
- FLP 中除自动化外逐个覆盖。辅助轨 `freeze` 须指向保留的原始乐器，`muted` 表示关闭的其他辅助，`recording` 仅用于确属独立的真实录音，例如人声。打印轨不能冒充录音。普通 Sampler 只允许明确指定的原始鼓采样，不能把已渲染乐器录音塞给它替代原件。使用 FL Keys 作刻意音效也需用户明确指定。

```powershell
python -IB scripts/selection.py seal 交付方案.json --out 导出记录.json
```

## 重开后改一个音

1. 重开实际交付文件，重新计算工程 SHA-256，核实与导出记录一致。逐轨看补丁、控制、信号路由和静音状态，关掉所有打印与冻结层，实际听原始演奏并另导整曲。保留真实宿主读回日志或检查记录。不要用第一份文件复制出第二份。只在副本中改音。
2. 每次挑一轨暴露的清楚起音，避开连奏重叠与键位开关。按原曲绝对时间从宿主导出该轨改前、改后 MIDI，保留起点空拍、速度图和控制器，各限一个文件轨和一个路由。只改一个音高，其他音符、力度、起止、控制和混音链不动。按相同导出设置重导，最好导出全段后按样本截出测试窗口，避免缺少上下文。实际送入音频试听工具复听，确认对应的音高变化，记录其他可能原因。复原后才改下一轨。
3. 在独立重开记录中填实测。下例 `start`、`end` 为改音 WAV 的原曲绝对秒数，区间左闭右开，需覆盖触键，最长 60 秒。文件可放其他工作子目录，路径相对该记录。

```json
{
  "host":"实际宿主与版本","project":"交付工程.flp","project_sha256":"重开时实测值",
  "reopen_evidence":"重开后的实测记录及日志位置","reopened":"重开重导.wav",
  "prints_off":true,"muted":[1],
  "tracks":[{
    "name":"主钢琴","channel_id":0,"insert":1,"editable":true,
    "plugin":"Pianoteq 9","preset":"Grand","controls":"CC64 踏板，通道 1","routing":"1 → Keys → Master",
    "midi":"主钢琴原.mid","edited_midi":"主钢琴改.mid","edited_audio":"改音总混片段.wav",
    "start":16,"end":20,"heard":"第 9 小节第二拍的钢琴高了三半音，其余声部稳定"
  }]
}
```

```powershell
python -IB scripts/selection.py verify 交付方案.json 导出记录.json 重开记录.json
```

脚本重新核对文件哈希、通道信息、候选及重开记录。直接比较试听与重导。整段误差 RMS 相对原版高于 −40 dB，或一秒窗口误差相对原版高于 −30 dB 时需复核。秒窗参考值下限为 −60 dBFS。对单音实验，提前 20 ms 之前已有明显差异时停止归因。从目标触键起扣除统一增益后，变化需达到重导误差的 4 倍且达到原段 RMS 的千分之一。重导噪声基线下限为 −120 dBFS。它们是保守筛查值，随机相位、轮换采样与时间效果可能需要额外重导和人工听辨。

`evidence_consistent` 只说明文件与提交记录相符，不能证明是谁从哪个宿主导出、是否真的关了打印、变化一定来自指定音符或补丁听起来更好。哈希不提供身份认证。未亲眼或通过可信宿主接口核实、没有真正听过对应音频时，必须注明未完成。遇到 `needs_review` 或 `unverified` 按轨排查。真实走带另按[交付流程](../../daw-arrange/SKILL.md#交付前走带)复测。

## 重导时随机混响不同

标准比较未通过时，先检查音符、预设与路由是否真的变化。若唯一差异来自并联混响的随机调制，且总混是干轨与全湿返回的线性和，可在每次导出总混的**同一遍**同步录下同轴、同增益的全湿返回总和。只适用于总线动态和母带之前的 mix。总线压缩、限幅、串行混响或后来单独重跑的返回均不适用。

在重开记录中增加 `"linear_returns":{"parallel_pre_master":true,"original":"原导同步全湿.wav","reopened":"重开同步全湿.wav","heard":"本次实际复听结果"}`。每个改音轨记录另给 `"edited_return":"该次改音同步全湿片段.wav"`。这些字段只在使用该方式时需要。

报告保留原混音误差，扣除各自返回后仍按原误差标准检查干声。返回强过干声、全曲相对电平变化超过 1 dB 或有声秒窗超过 3 dB 会要求核查。实际预设、返回是否只出湿声、调制和尾音仍需在宿主核对。程序无法核实录音来自同一次播放。
