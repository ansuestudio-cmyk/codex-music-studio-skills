# 从宿主导出的混音独立做母带

在同一份可编辑工程里完成混音，关闭不该出声的打印层和母带链。按[交付流程](delivery.md)直接导出未加母带的 mix.wav，用这份文件做 selection 封存和重开比较。与 raw.wav 保持相同起点、速度、长度和尾音余量。只有一个立体声文件时，能做母带，不能由此证明已完成分轨混音。

在用户指定目录内准备母带方案。下例仅示意参数格式，按本曲实际峰值、动态和复听目标调整。前段按需要选 `eq`、`comp`、`mb`。最后只用一个 `max` 或 `limit`。可用 `python -IB scripts/fx.py params max` 查本机参数。

```json
{
  "master": [
    {"effect":"max", "settings":{"max_input_gain_db":4, "max_output_level":-1.5}}
  ],
  "ceiling_dbtp":-1.1,
  "preview_seconds":12
}
```

```powershell
python -IB scripts/master.py mix.wav 母带.json --out 独立母带
```

使用绝对脚本路径和新目录。脚本在独立后台进程对全长 44.1 或 48 kHz WAV 实做指定 VST3 处理，不改工程和原混音。以原采样率写等长浮点双声道 master.wav，单声道输入会复制到左右。若实测真峰值超过 ceiling_dbtp，只收回必要电平并留 0.1 dB 余量，再测一次。

1. 实听 matched/compare.wav，先混音后母带。默认围绕变化明显处截取至多 20 秒，可用 preview_start_s 和 preview_seconds 指定原曲时间。遇到空段请另选有声位置。用原电平重听最密段、首尾和单声道。只拉响、疑似时移、配平后动态与频带差异过小都会提示复核。透明处理也可能触发，别为消除提示硬加效果。
2. report.json 记录输入和成品的 SHA-256、完整响度与真峰值、参数读回、状态文件、母带输出回收量及建议复听位置。states/ 保留 VST3 状态。recipe.json 自动带上原混音 source_sha256，复跑时绑定同一份输入。首次也可填入封存过的混音哈希。退出码 1 表示失败，2 表示需要复核。结果 master_only 仅覆盖独立母带。
3. 在 delivery.json 中使用 `"preview_stage":"mix"`。保留真实 raw 和 mix 路径，把 master 与 release 都指向 `独立母带/master.wav`，使用相同 ceiling_dbtp。将实际旁路、状态位置和复听记录写入 master_evidence。照常运行 `python -IB scripts/delivery.py verify delivery.json`。该报告不含分轨，不能充当 finish 字段。
