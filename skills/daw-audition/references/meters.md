# MiniMeters、相位与混响检查

按任务选用，命令相对 daw-audition 技能目录。

```powershell
python -IB ../daw-mixer/scripts/meters.py 片段.wav --meter Quad --start 0 --seconds 4 --out 新的仪表图.png
python -IB scripts/compare.py 参考.wav 候选.wav --start 0 --seconds 4
```

第一条对本地音频在独立 Windows 桌面托管真实 [MiniMeters](https://minimeters.app/) 插件，不经声卡、不抓取用户桌面。用图像查看工具实际看结果。短窗口末帧，选准起点和时长，需要时分段抓取。空图、试用弹窗、没送入信号都不算检查完成。

第二条仅量测解码后 44.1 kHz 双声道选段，样本峰值和估算真峰值分列，原生采样率成品需另测。起止时间按相对本段峰值 −40 dB，频带百分比的分母含 20 Hz 至 20 kHz 以外能量。`mono_rms_delta_db` 比较 (L+R)/2 与双声道 RMS，最低显示 −160 dB。相关系数为负或折叠损失较大时回听单声道，确认丢失的是重要声部还是有意的空间层。不把离线数值冒充 MiniMeters 或听感。

1. **音色与鼓**。对同一音高、力度、乐句和接近的响度，比较 Spectrogram、Spectrum 的泛音亮度、基频滑动与噪声，Waveform、Oscilloscope 的起音、音头和衰减。低鼓区分 click、下滑主体和低尾。先选源和奏法，再调滤波、音高包络、失谐与饱和。记录一项具体差异，修改后再比。频谱峰可能是泛音。原曲混合声不能直接当干声目标。
2. **混音**。同段比较参考、总混和关键分组。看主唱与伴奏遮蔽、底鼓与贝斯叠加、削顶、宽度及 Stereometer，检查单声道折叠。辅用 [PSP Metra](https://www.pspaudioware.com/products/psp-metra) 查真峰值和响度，脚本参数为 Metra。不要从末帧推断全曲 LUFS。
3. **混响**。分别看同时间轴的干声、全湿返回和合成。用有停顿的乐句检查直达声泄漏、前延迟、低中频拖尾和下一句起音。看完再听，长尾不遮字，湿声单听与全曲结论分开。短窗末点不等于 RT60。

[TONIQ](https://insektiq.com/manual) 可从指定短音频辅助判音、辨认鼓点，按当前授权和实际模式使用。[Prism](https://aurallysound.com/products/prism) 或 NeuralNote 可交叉核对。区分音符识别和音色辨认。不能保证可导出、无串轨或自动得到原音源。未实际用到的仪表、插件和主观试听要如实注明。
