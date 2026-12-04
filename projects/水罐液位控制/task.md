水罐液位控制（评委题面）

现场有一座 5 m³ 水罐，配进水阀 FillValve、排水阀 DrainValve，罐顶装高液位开关 LevelHigh，罐底装低液位开关 LevelLow。操作面板上有启动按钮 FillBtn、排水按钮 DrainBtn。

要求：
1) 按下 FillBtn，进水阀打开；液位升到高液位（LevelHigh=1）时停止进水。
2) 停止进水后打开排水阀；液位降到低液位（LevelLow=1）时关排水阀，回待机。
3) 待机状态下按 DrainBtn 可直接排水，排到低液位自动停。
4) 联锁：
   a. LevelLow=1 时不允许开进水阀（防止空罐进水）；
   b. 高液位持续 10 秒仍未停止进水时，强制关闭进水阀并置故障位 Fault。
5) Fault 为 DO 点，置位后需按 DrainBtn 复位。
6) 按钮为点动（脉冲），液位开关为电平信号。
