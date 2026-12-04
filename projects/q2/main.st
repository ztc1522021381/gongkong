PROGRAM SortControl
VAR_INPUT
  PartAtEntry : BOOL;
  PartAtSort : BOOL;
  HeightHigh : BOOL;
  CylUp : BOOL;
  CylDown : BOOL;
  VfdReady : BOOL;
  SafetyDoor : BOOL;
  EStop : BOOL;
  StartBtn : BOOL;
  StopBtn : BOOL;
END_VAR
VAR_OUTPUT
  BeltRun : BOOL;
  CylPushA : BOOL;
  CylPushB : BOOL;
  LampGreen : BOOL;
  LampRed : BOOL;
END_VAR
VAR
  state : INT;
  count : INT;
  errCode : INT;
  tPos : INT;
  tCyl : INT;
  tJam : INT;
  startLock : BOOL;
  safetyOK : BOOL;
END_VAR
(* 10ms scan, timers accumulate with literal to avoid VAR-init pitfall *)
safetyOK := SafetyDoor AND EStop;
IF state = 20 THEN
  tPos := tPos + 10;
ELSE
  tPos := 0;
END_IF
IF (state = 30) AND CylUp THEN
  tCyl := tCyl + 10;
ELSE
  tCyl := 0;
END_IF
IF PartAtEntry AND (state >= 10) AND (state <= 35) THEN
  tJam := tJam + 10;
ELSE
  tJam := 0;
END_IF
IF NOT StartBtn THEN
  startLock := FALSE;
END_IF
IF NOT safetyOK THEN
  BeltRun := FALSE;
  CylPushA := FALSE;
  CylPushB := FALSE;
  LampGreen := FALSE;
  LampRed := TRUE;
  state := 0;
  errCode := 1;
  startLock := TRUE;
ELSIF state = 60 THEN
  BeltRun := FALSE;
  CylPushA := FALSE;
  CylPushB := FALSE;
  LampGreen := FALSE;
  LampRed := TRUE;
  IF StopBtn THEN
    state := 0;
    errCode := 0;
    tJam := 0;
    startLock := TRUE;
  END_IF
ELSIF tJam >= 5000 THEN
  BeltRun := FALSE;
  CylPushA := FALSE;
  CylPushB := FALSE;
  LampGreen := FALSE;
  LampRed := TRUE;
  state := 60;
  errCode := 2;
  startLock := TRUE;
ELSE
  CASE state OF
    0:
      BeltRun := FALSE;
      CylPushA := FALSE;
      CylPushB := FALSE;
      LampGreen := FALSE;
      LampRed := (errCode <> 0);
      IF StartBtn AND CylDown AND VfdReady AND NOT startLock THEN
        count := 0;
        errCode := 0;
        tPos := 0;
        tCyl := 0;
        tJam := 0;
        state := 10;
      END_IF
    10:
      BeltRun := TRUE;
      CylPushA := FALSE;
      CylPushB := FALSE;
      LampGreen := TRUE;
      LampRed := FALSE;
      IF PartAtEntry THEN
        state := 20;
      END_IF
      IF StopBtn THEN
        state := 0;
        startLock := TRUE;
      END_IF
    20:
      BeltRun := TRUE;
      CylPushA := FALSE;
      CylPushB := FALSE;
      LampGreen := TRUE;
      LampRed := FALSE;
      IF tPos >= 2000 THEN
        state := 30;
      END_IF
      IF StopBtn THEN
        state := 0;
        startLock := TRUE;
      END_IF
    30:
      BeltRun := FALSE;
      LampGreen := FALSE;
      LampRed := FALSE;
      IF HeightHigh THEN
        CylPushA := TRUE;
        CylPushB := FALSE;
      ELSE
        CylPushA := FALSE;
        CylPushB := TRUE;
      END_IF
      IF CylUp AND (tCyl >= 500) THEN
        CylPushA := FALSE;
        CylPushB := FALSE;
        count := count + 1;
        IF count >= 10 THEN
          state := 40;
        ELSE
          state := 35;
        END_IF
      END_IF
      IF StopBtn THEN
        CylPushA := FALSE;
        CylPushB := FALSE;
        state := 0;
        startLock := TRUE;
      END_IF
    35:
      BeltRun := TRUE;
      CylPushA := FALSE;
      CylPushB := FALSE;
      LampGreen := TRUE;
      LampRed := FALSE;
      IF NOT PartAtEntry AND NOT PartAtSort THEN
        state := 10;
      END_IF
      IF StopBtn THEN
        state := 0;
        startLock := TRUE;
      END_IF
    40:
      BeltRun := FALSE;
      CylPushA := FALSE;
      CylPushB := FALSE;
      LampGreen := TRUE;
      LampRed := FALSE;
      IF StopBtn THEN
        count := 0;
        state := 0;
        startLock := TRUE;
      END_IF
  ELSE
    state := 0;
  END_CASE
END_IF
END_PROGRAM