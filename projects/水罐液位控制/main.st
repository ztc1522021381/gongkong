PROGRAM Tank
VAR
  FillBtn : BOOL;
  DrainBtn : BOOL;
  LevelHigh : BOOL;
  LevelLow : BOOL;
  FillValve : BOOL;
  DrainValve : BOOL;
  Fault : BOOL;
  state : INT;
  t : INT;
  tHigh : INT;
END_VAR
  (* 输出每周期重算，不依赖上一周期的残留值 *)
  FillValve := FALSE;
  DrainValve := FALSE;

  (* 联锁 b：高液位持续 10s（1000 周期 @10ms）仍未停进水 → 强制关阀并置故障 *)
  IF LevelHigh THEN
    tHigh := tHigh + 1;
  ELSE
    tHigh := 0;
  END_IF;
  IF tHigh >= 1000 THEN
    Fault := TRUE;
  END_IF;

  (* 故障复位：Fault 置位后按 DrainBtn 复位（复位优先于排水启动） *)
  IF Fault AND DrainBtn THEN
    Fault := FALSE;
    tHigh := 0;
  END_IF;

  (* 联锁 a：低液位禁止进水；故障未复位前同样禁止进水 *)
  IF LevelLow OR Fault THEN
    state := 0;
  END_IF;

  CASE state OF
  0:
    IF FillBtn AND NOT LevelLow AND NOT Fault THEN
      state := 1;
    ELSIF DrainBtn AND NOT Fault THEN
      state := 2;
    END_IF;
  1:
    FillValve := TRUE;
    IF LevelHigh THEN
      state := 2;
    END_IF;
  2:
    DrainValve := TRUE;
    t := t + 1;
    IF LevelLow THEN
      state := 0;
      t := 0;
    END_IF;
  ELSE
    state := 0;
  END_CASE;

  (* 兜底：低液位或故障时进水阀必须为 0 *)
  IF LevelLow OR Fault THEN
    FillValve := FALSE;
  END_IF;
END_PROGRAM
