# 给单线草稿补回轻重

选有辨识度且独立清晰的一句。听准参考和草稿的每个音，先把按键时值与自然余音分开。试奏必须是同一个预设、同一增益和起点、同一混响与控制状态，不做响度归一化。保留原始草稿。已有人手力度、控制器、复音或叠音不要交给这个工具。

## 用选中的音色实奏三遍

命令从 daw-audition 目录执行。将示例里的预设 ID 换成已选定的真实预设。草稿为 [replay.py](replay.md) 生成的单线 MIDI，至少 4 音，全为力度 80。参考必须和草稿按同一个文件起点对齐，非零时间偏移需先同步。

```powershell
python -IB scripts/touch.py prepare 草稿/draft.mid --out 试奏
foreach ($v in 52,80,108) {
  python -IB scripts/audition.py stem 预设ID --midi "试奏/v$v.mid" --out "试奏/v$v"
}
python -IB scripts/touch.py fit 草稿/draft.mid 独立参考.wav 试奏 --out 轻重
```

自制合成音色可将循环内的命令换成 `python -IB ../daw-synthesis/scripts/synth.py render 试调/recall.json --stem --midi "试奏/v$v.mid" --out "试奏/v$v"`。全程使用同一个已验证的状态。工具核对 MIDI 和录音摘要，有预设 ID 时还核对 ID。没有 ID 的补丁必须另行核对保存的状态。

对比同一音前约 12 毫秒至起音后 125 毫秒内最强的三个 22 毫秒窗口，去掉整体电平偏移。只有三档都逐级增强、总跨度大于 2 dB 且有足够信号时才估相对力度，结果限定在试过的范围。少于 4 个或不足六成音符可靠时保留原谱。其他音的 80 仍待复核。

## 再导一遍听差别

先看 `轻重/touch.json`。状态 `no_change` 不导出候选。先检查是否不响应力度、只变音色、音源偏晚或干轨受压缩。回到音源试听实际映射。用户指定的音色和推子保留。状态 `audition` 时才运行下面两步，合成器仍沿用同一补丁。

```powershell
python -IB scripts/audition.py stem 预设ID --midi 轻重/touch.mid --out 轻重/复奏
python -IB scripts/touch.py check 草稿/draft.mid 独立参考.wav 试奏 轻重/复奏 --out 复核
```

`before_db` 和 `after_db` 为有效音头去除各自整体偏移后的平均绝对偏差。下降超过 0.1 dB 才进入 `compare_by_ear`，否则 `keep_original`。退出码 2 为无可靠改进，1 为输入错误。依次听参考、原草稿、候选，特别注意重拍、弱起、快速连音和换音区，回到合奏再判断。变得僵硬就保留原版手调。这里不能估绝对力度、换奏法、恢复踏板或推断长音表情。
