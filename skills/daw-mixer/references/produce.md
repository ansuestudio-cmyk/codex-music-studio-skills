# 先听分轨，再用同一份方案做到母带

适合本次已有同轴干声分轨的整曲。所有轨从同一采样点开始，保持相对电平和前后休止。可先只填[分轨方案](finish.md)中的 stems 和各轨的 id、file。命令路径相对本技能，使用不同的新目录。

```powershell
python -IB scripts/produce.py listen 处理方案.json --out 初听
python -IB scripts/produce.py render 处理方案.json --reference 同轴原混.wav --out 完整试做
```

1. 初听阶段不加载效果器。`listen/report.json` 列出分轨声道折叠、峰值和分频段的同时发声位置。打开相应的 `pair-XX.wav`，顺序为单独 A、单独 B、两轨相加。全程共用一个试听增益。听清谁在前景、低频互相加强还是抵消、两条线是否都能辨认。200 ms 窗、100 ms 步长，在五段频率里分别找两条最响轨中较弱者能量最高的位置。共同发声也可能正是需要的和声。回到合奏低音量、单声道与原电平再判断。
2. 写入本曲实际决定的增益、声像、必要的效果器参数、全湿发送和独立母带链，按[分轨实做](finish.md)核实读回。可以保留原声。禁止套用示例的整套数值。已有决策时直接运行 render。没有参考时省略 `--reference`。有参考时须与输入分轨对齐，至少覆盖分轨全长，比较时只取这一段，另外保留母带的完整效果尾音。
3. 读 `progress.json`。听 `render/matched/compare.wav` 以及 `render/moves/` 下的逐项开关对照。复刻时加听 `reference/01/compare.wav` 等[差异片段](../../daw-audition/references/rebuild.md)。反复渲染同一效果器也可能有随机变化。若变化只在混响，回听干声再判断音符与起音。先修源，重做同一句，再听整曲前后衔接。
4. `listen_only` 是初听，`needs_review` 或 `incomplete` 要检查警告或错误。`offline_audio_only` 表示真实离线混音、母带与逐轨重加已复核。上述状态均不能证明用户工程已完成。将确认过的处理落实回宿主，保存、重开、重导、走带并做[同工程交付检查](delivery.md)。已在宿主混好的歌曲直接走[整曲独立母带](master.md)。
