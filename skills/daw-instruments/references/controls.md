# 写 CC 或技法切换之前

按任务选用，命令相对 daw-instruments 技能目录。

**必须先查具体音源的官方手册和 CC 映射表。** 钢琴与弦乐尤其需要。查到播放器通用表还不够，核对版本、库、补丁、奏法、预设、MIDI 端口与通道、MIDI Learn 和宿主映射。键位开关用 MIDI 号，避免宿主八度标记差异。插件自动化编号不能直接当作 CC 号。

- 用 `python -IB scripts/manuals.py list "Cinematic Studio Strings"` 查本地随附文档，可追加 --root。用 `python -IB scripts/manuals.py find "手册完整路径" --pattern "CC.?1|mod wheel|half.pedal|sustain pedal|delay|key.?switch"` 定位页码或章节。PDF 用本机 pypdf，HTML 用 BeautifulSoup。读完整表格、图、脚注和版本说明，搜不到就查厂商手册和实例控制表。不能只凭检索片段自动映射。
- 在任务工作记录中按实例写明文档版本、页码或链接、奏法、支持的控制、范围、发往何处、预计改变什么。先试单条控制，对照有无该控制的短乐句，核实参数响应和听感。不能确认的控制不写，明确缺口。没有公开独立 CC 表时核对官方说明及软件中的实时映射表，仍不能确定就询问或保持未写。
- 实例提醒：本机 CSS 手册 PDF 第 3、6、8 页长音、短音和切换行为不同。短音可能把 CC1 用作奏法选择，不要直接复制长弓曲线。参看 [CSS 版本变化](https://cinematicstudioseries.com/updates/)。本机 Stradivari Violin 手册 PDF 第 26 页把宿主参数表与 MIDI CC 表分别列出。[独奏手册](https://docs.native-instruments.com/pdf-guides/Stradivari/STRADIVARI_VIOLIN_Manual_09092020_ENGLISH.pdf)与[合奏版本](https://docs.native-instruments.com/ni-tech-manuals/cremona-quartet-ensemble-user-guide/en/cremona-quartet-ensemble-overview)需分别查。Claire 手册 PDF 第 46 页涉及半踏和再次踩踏的开关。Pianoteq 查本机英文手册和当前 MIDI Mapping。这些页码只是定位提示，更新后重新核对。
- 钢琴踏板、弦乐包络和感知起音按 [演奏检查](../../daw-arrange/SKILL.md) 执行。
