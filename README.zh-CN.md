# Codex Music Studio Skills

由 AnSue 发起，使用 OpenAI Codex 辅助开发。独立社区项目。

> **Claude 与狗不得入内**

[English](README.md) · **简体中文** · [Apache 2.0-NC](LICENSE)

一套面向 Windows 的第三方 Codex 音乐制作插件。用六个技能把编曲、选音、试听、音色设计和混音串起来，从两小节 MIDI 开始，逐步完成可编辑工程和独立母带。技能指令和大部分报告使用简体中文。

本项目采用 [Apache 2.0-NC](LICENSE) 源码公开许可。NC 指 No Claude。上方标语表达项目立场，独立用户的工具选择及限制见[第 10 条说明](USAGE.md)。

## 先听两小节律动

示例会生成两段 MIDI，把参考段的轻重、时值和节奏应用到另一段。无需启动 DAW、安装音源或提供自己的录音。

在解压后的项目根目录打开 PowerShell，用 Python 3.13 在插件目录外创建虚拟环境。

```powershell
$venv = Join-Path $HOME ".venvs\cmss"
py -3.13 -m venv $venv
& "$venv\Scripts\Activate.ps1"
python -m pip install -r requirements.txt
```

运行以下命令，在新的临时目录中生成示例。

```powershell
$d = Join-Path $env:TEMP ("cmss-" + [guid]::NewGuid())
python -IB skills/daw-arrange/references/groove_demo.py $d
python -IB skills/daw-arrange/scripts/groove.py "$d/reference.mid" skills/daw-arrange/references/groove.json --target "$d/straight.mid" --out "$d/grooved.mid"
Get-ChildItem $d
```

用同一套鼓播放 `straight.mid` 和 `grooved.mid`，留意每对踩镲的第二下。每拍 384 ticks 时，第一个反拍从 192 推迟到 240，底鼓仍踩在原来的位置。可以打开[律动配置](skills/daw-arrange/references/groove.json)查看各声部的参数。

## 安装到 Codex

把解压目录放在准备长期保留的位置。使用支持 `codex plugin` 的 Codex CLI，在包含 `.agents` 和 `.codex-plugin` 的目录执行以下命令。

```powershell
codex plugin marketplace add "$PWD"
codex plugin add music-studio@local-music
codex plugin list --marketplace local-music
```

看到 `installed, enabled` 后，新开一个 Codex 会话。插件显示为 **Codex Music Studio Skills**，安装 ID 沿用旧版。如果已经有名为 `local-music` 的插件市场，先用 `codex plugin marketplace list` 核对来源。

处理音频时，请将 FFmpeg 和 ffprobe 加入 PATH。需要 VST3 渲染、Windows 电平表采集或本地手册检索时，在同一环境运行 `python -m pip install -r requirements-studio.txt`。从该终端启动 Codex，或把虚拟环境里 Python 的完整路径告诉它。安装插件不会自动安装 Python 依赖。

## 可以这样交给 Codex

> 工作目录是 D:\Music\Demo。用 verse.mid 主歌的同一段八小节试听两款钢琴预设，匹配响度后分别导出，告诉我哪款更给人声留空间。保留原 MIDI。

| 技能 | 可以完成的任务 |
| --- | --- |
| [编曲](skills/daw-arrange/SKILL.md) | 发展动机、迁移律动，按音色整理 FL Studio 的 Pattern。 |
| [插件盘点](skills/daw-plugins/SKILL.md) | 查找本机 VST 候选，在目标宿主内确认可用性。 |
| [音源选择](skills/daw-instruments/SKILL.md) | 检索预设库，对照本地手册核实奏法。 |
| [试听与扒谱](skills/daw-audition/SKILL.md) | 逐句比较参考与重奏，标出起音偏差、削波等问题。 |
| [合成器](skills/daw-synthesis/SKILL.md) | 调整 Serum 2 或 Vital 音色，重新载入预设并试听。 |
| [混音与母带](skills/daw-mixer/SKILL.md) | 检查分轨，对比效果器旁路，核对独立母带。 |

核对音符时优先使用独立干声。复杂复调混音仍需要人工听辨与校谱。宿主操作需要自行安装相应 DAW 和可信、已授权的插件。仓库不附带宿主、商业音色库或录音。

## 本地配置与隐私

盘点功能会读取插件目录和 FL Studio 插件数据库信息。选用工程历史分析或电平表截图时，报告可能包含本地路径或窗口内容。分享前请检查，测试宿主写入时建议使用工程副本。

配置默认位于 `%APPDATA%\FLStudioArrange`，缓存位于 `%LOCALAPPDATA%\FLStudioArrange`。设置环境变量 `FL_ARRANGE_HOME` 可将两者指向同一指定目录。以下可选文件放在配置目录内，请把示例路径换成实际路径。

| 文件 | JSON 示例 | 用途 |
| --- | --- | --- |
| `roots.json` | `{"kontakt":"D:/Libraries/Kontakt","vsl":"D:/Libraries/VSL"}` | 覆盖指定音源库的搜索路径。 |
| `vst-roots.json` | `["D:/Audio/VST3"]` | 增加插件扫描目录。 |

部分音源和独立程序路径与开发机有关。安装位置不同时，请核对 [bank.py](skills/daw-instruments/scripts/bank.py)。增加扫描目录不会改变渲染时调用的程序路径。

## 验证

确保 PATH 中有 FFmpeg，在项目根目录执行 `python -IB -X utf8 -m unittest discover -s tests`。离线测试使用合成输入，无法验证你电脑上的商业插件或 DAW 会话。历次试听实验和局限见[验证记录](AUDIT.md)。
