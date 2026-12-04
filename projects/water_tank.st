PROGRAM WaterTank
VAR
  FillBtn : BOOL;
  DrainBtn : BOOL;
  LevelHigh : BOOL;
  LevelLow : BOOL;
  FillValve : BOOL;
  DrainValve : BOOL;
  state : INT;
  Timer : INT;
  FillBtnPrev : BOOL;
  DrainBtnPrev : BOOL;
END_VAR

Timer := Timer + 1;  (* +1 per 10ms scan *)

CASE state OF
  0:  (* IDLE *)
    Timer := 0;
    FillValve := FALSE;
    DrainValve := FALSE;
    IF FillBtn AND NOT FillBtnPrev AND LevelLow THEN
      state := 10;
    ELSIF DrainBtn AND NOT DrainBtnPrev AND NOT LevelLow THEN
      state := 20;
    END_IF;
  10:  (* FILLING *)
    FillValve := TRUE;
    DrainValve := FALSE;
    IF LevelHigh THEN
      state := 30;
    ELSIF NOT FillBtn THEN
      state := 0;
    ELSIF Timer > 3000 THEN  (* 30s fill timeout *)
      state := 40;
    END_IF;
  20:  (* DRAINING *)
    FillValve := FALSE;
    DrainValve := TRUE;
    IF LevelLow OR NOT DrainBtn THEN
      state := 0;
    END_IF;
  30:  (* FULL *)
    FillValve := FALSE;
    DrainValve := FALSE;
    IF NOT LevelHigh THEN
      state := 0;
    END_IF;
  40:  (* FAULT: fill timeout *)
    FillValve := FALSE;
    DrainValve := FALSE;
    IF NOT FillBtn THEN
      state := 0;
    END_IF;
ELSE
  state := 0;
END_CASE;

FillBtnPrev := FillBtn;
DrainBtnPrev := DrainBtn;
END_PROGRAM