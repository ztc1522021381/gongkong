PROGRAM Tank
VAR
  FillBtn : BOOL;
  DrainBtn : BOOL;
  LevelHigh : BOOL;
  LevelLow : BOOL;
  FillValve : BOOL;
  DrainValve : BOOL;
  state : INT;
  t : INT;
END_VAR
  IF FillBtn THEN state := 1; END_IF;
  CASE state OF
  0: FillValve := FALSE; DrainValve := FALSE;
  1: FillValve := TRUE;
     IF LevelHigh THEN state := 2; END_IF;
  2: DrainValve := TRUE; FillValve := FALSE;
     t := t + 1;
     IF LevelLow THEN state := 0; t := 0; END_IF;
  END_CASE;
END_PROGRAM
