PROGRAM DelayStart
VAR
    Start : BOOL;
    Motor : BOOL;
    TimerMs : INT;
END_VAR
(* 自实现延时启动：扫描周期 10ms，300ms = 30 次计数，不依赖标准库定时器 *)
IF Start THEN
    IF TimerMs < 300 THEN
        TimerMs := TimerMs + 10;
    END_IF;
    IF TimerMs >= 300 THEN
        Motor := TRUE;
    END_IF;
ELSE
    TimerMs := 0;
    Motor := FALSE;
END_IF;
END_PROGRAM
