PROGRAM StartStopLatch
VAR_INPUT
    Start : BOOL;   (* 启动按钮，常开 *)
    Stop  : BOOL;   (* 停止按钮，常开；Stop 优先 *)
END_VAR
VAR_OUTPUT
    Motor : BOOL;   (* 自锁输出 *)
END_VAR

(* Stop 优先：Stop=1 时无论 Start 为何值都强制断开 *)
IF Stop THEN
    Motor := FALSE;
ELSIF Start THEN
    Motor := TRUE;
END_IF;

END_PROGRAM