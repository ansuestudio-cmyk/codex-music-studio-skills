# 混响怎么挑，推子怎么留

**先听最拥挤的副歌和一句带停顿的主歌。** 人声位置不清时先查编排、干声频段和音量平衡。空间太挤时先关返回听干声。以下是建议的试调范围，依据空间角色选择，曲风只决定从哪里试起。秒数为尾长的听觉目标，毫秒为前延迟。不同插件的参数定义、预设与实际尾音不同。

## 长尾与回声怎么复核

返回检查先看干轨相对峰值 −80 dB 后 60 ms 的湿声活动和末端是否截断。钢琴等本来就会慢慢衰减，另按 10 ms 窗比较各自相对电平从 −24 到 −60 dB 的七个末点。多个门限都出现延长、末段持续下降，才把它当作长尾线索。看 `decay.extension_ms` 和 `wet_progression`，复听独立湿声及合奏，确认前一音尾巴没有盖住下一句。相对门限不能代替实际听感，也不能换算为标准混响时间。

独立的晚到尖峰、平稳噪声、只有延后的干声副本都可能让尾音读数偏长。延迟效果允许单独的长回声。短延迟、刻意截门和很短的房间可能仍有提示，请注明听到的作用并在宿主核实。不要为了消除提示而加长效果或增加发送量。

## 按曲风与声部开始

| 用途 | 优先试 | 尾长 / 前延迟 | 试听要点 |
|---|---|---|---|
| 华语抒情、民谣，近距离钢琴和木吉他 | Seventh Heaven Professional 的小房间或 Chamber | 0.6–1.2 s / 10–25 ms | 拨弦、踏板、换气要留得住。若人声需更远，另建较长返回 |
| 流行主唱、R&B、K-Pop 副歌 | Supernova Verb 的 Vocal Plate 或 Seventh Heaven 板式 | 1.2–2.1 s / 35–70 ms | 让字头先过，硬齿音可在发送前去齿。尾音处才增加空间时自动化独立插件增益 |
| 密集流行、电吉他和多层和声 | Neoverb，短反射配较暗尾音 | 0.7–1.5 s / 15–40 ms | 若中频拥挤，先收尾长和发送，再试混响 EQ。唱词空档别突然泛滥 |
| House、Trance、Future Bass、电子 Pluck | Crystalline 或 Supernova | 0.5–1.5 s / 15–45 ms | 节拍同步后按下一次重音微调。需要时让干声触发湿声闪避，低鼓与 Sub 先留干 |
| Hip-hop、Trap 的主唱和军鼓 | 短 Plate、Room，Supernova Delay 独立点缀 | 0.35–0.9 s / 10–40 ms | 军鼓尾音让开后续节拍。句尾回声从八分或附点八分试，监听重复词与低频 |
| 摇滚、真鼓、现场乐队 | Seventh Heaven 的 Room、Chamber 或 Neoverb | 0.4–1.1 s / 5–20 ms | 先听鼓库自带 Room 和 Overhead，检查单声道。鼓壳和镲片可用不同发送量 |
| 电影配乐、弦乐分部和管弦 | Synchron Stage Reverb，或 Seventh Heaven Hall | 1.4–2.5 s / 8–35 ms | 保持舞台视角与前后排。维也纳库已有空间先听近远麦，避免双重大厅。不同定位有需要才拆多条返回 |
| 氛围、梦幻流行、Vocal Chop、转场 | Reach、Supernova 或 Crystalline | 2.5–6 s / 30–90 ms | 长尾限于选定声部。换和弦时听是否撞音，先收低中频、反馈或延长前延迟 |
| 不确定源信号适合哪种空间 | learn:reverb 做草案，再与同类短房间比 | 从短、少量开始 | 用代表乐句学习，在合奏里重新判断远近，不照搬默认输出 |

**工具区别**　[Seventh Heaven Professional](https://www.liquidsonics.com/software/seventh-heaven-professional/) 可比较早反射和晚期尾音。[Synchron Stage Reverb](https://www.vsl.co.at/manuals/synchron-stage-reverb/synchron-stage-reverb) 适合组织舞台空间，纯湿发送不会自动替干声完成声像定位。[Neoverb](https://downloads.izotope.com/docs/neoverb/en/index.html) 可混合不同空间。[Crystalline](https://babyaud.io/docs/crystalline-manual) 有同步、闪避、冻结等创意控制。[Reach](https://sinuslabs.io/products/reach) 可组合调制与混响。[Supernova](https://nuroaudio.com/pages/supernova) 是组合效果，Verb 和 Delay 可分别使用，Delay 本身承担节奏回声。[learn:reverb](https://www.sonible.com/products/learnreverb/) 适合初选。先核实安装版本和实际可调参数。

## 路由与验收

1. 源轨 → 对应分组 → Master，保留一条干声路径。再从源轨或分组发送到独立 FX 返回 → Master 或合适的下游分组。通常用推子后发送，让用户改变声部音量时空间跟随。避免源轨与分组重复发送、分组后再直通 Master、反馈环和两份干声。参见 [FL Mixer](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/mixer.htm) 与 [Cubase 效果通道](https://www.steinberg.help/r/cubase-pro/15.0/en/cubase_nuendo/topics/tracks_about/tracks_about_fx_channel_tracks_c.html)。
2. 有混响就建立命名明确的独立返回。先试一条 Room，确需第二种距离再加 Plate 或 Hall。Delay 另设。插件干声关、湿声全开，宿主槽位混合不引回干声。发送量从静音逐渐增加，找到刚能感到空间的位置再回收一点。统一干湿总线时维持延迟补偿。
3. 空间浑浊时先缩短尾音、降低发送或削弱返回低中频。人声可从 120–220 Hz 附近试高通，亮镲或齿音可在 6–10 kHz 附近试缓降。低音乐器与管弦不能机械套数值。返回轨压缩器可由主唱外部触发，先试 1–3 dB 增益衰减。预延迟可保护字头，包络让出下一拍。以四分音符为一拍时，四分音符为 60000/BPM 毫秒，附点八分为其 0.75 倍。若乐谱速度以附点四分音符为一拍，则附点八分为该拍时长的一半。变速段按宿主实际速度图复核，只用这些换算寻找节奏起点。
4. **检查干声、返回、合成**。独听返回有没有干声复制或突然截断。用 MiniMeters 检查停顿和换拍，再将返回静音、恢复，等响度比较可懂度、声源距离和低频。检查分轨相加时只算一份湿声。导出保留自然尾音。

## 闪避不动推子

- 底鼓触发贝斯时，把底鼓以检测信号送进贝斯轨上的 [Pro-C 2](https://prod.fabfilter.com/downloads/pdf/help/ffproc2-manual.pdf)。在宿主映射外部输入，插件选外部检测。FL 的 [Wrapper](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/wrapper.htm) 要核实实际输入号。不要把底鼓再混进贝斯。先试 2:1–4:1、起动 1–10 ms、释放 60–180 ms，阈值调到碰撞时约 1–4 dB 衰减。低频出现咔哒声时放慢包络。试听独奏、全曲、停鼓处，观察衰减是否跟着实际鼓点释放。
- 只冲突在局部，查出频段后用 [Pro-Q 4 动态段](https://prod.fabfilter.com/help/pro-q/using/dynamic-eq) 或 [Pro-MB 外部输入](https://www.fabfilter.com/help/pro-mb/support/externalsidechaining)，也可比较 [Trackspacer](https://www.wavesfactory.com/audio-plugins/manuals/Trackspacer-User-Manual.pdf) 或 Neutron 5 Unmask。不要为了低频碰撞压掉整条贝斯的中频轮廓。
- 需要舞曲抽吸时，在 [Kickstart 2](https://downloads.cableguys.com/Nicky-Romero-Kickstart-2-Manual.pdf)、[ShaperBox 3](https://downloads.cableguys.com/Cableguys-ShaperBox-3-Manual.pdf)、[Duck](https://deviousmachines.com/manuals/Duck%20Manual.pdf) 或熟悉的包络插件内部做。切分或停鼓时确认音频或 MIDI 触发，避免机械四拍误压。插件参数自动化要指向具体实例。用户的音量推子、已有控制器映射和手动平衡保留。

本页工作次序参考 Roey Izhaki [《混音指南》中文目录](https://book.douban.com/subject/5957920/)，包括参考曲、监听、动态、空间、自动化及替代方式。推子保留属于用户要求。表格中的曲风匹配与数值为试调建议，未引用书中固定配方。
