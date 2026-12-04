PROGRAM WashingMachine
VAR_INPUT
    DoorLocked : BOOL;
    LevelLow : BOOL;
    LevelHigh : BOOL;
    PumpOverload : BOOL;
    MotorOverheat : BOOL;
    StartBtn : BOOL;
    StopBtn : BOOL;
END_VAR
VAR_OUTPUT
    InletValve : BOOL;
    DrainPump : BOOL;
    DrumFwd : BOOL;
    DrumRev : BOOL;
    Heater : BOOL;
    DoorLock : BOOL;
    DetergentValve : BOOL;
    AlarmLamp : BOOL;
END_VAR
VAR
    state : INT := 0;
    washStep : INT := 0;
    washCycles : INT := 0;
    tHeat : TIME := T#0s;
    tWash : TIME := T#0s;
    tSpin : TIME := T#0s;
    tDrain : TIME := T#0s;
    fault : BOOL := FALSE;
END_VAR

InletValve := FALSE;
DrainPump := FALSE;
DrumFwd := FALSE;
DrumRev := FALSE;
Heater := FALSE;
DetergentValve := FALSE;
DoorLock := FALSE;
AlarmLamp := FALSE;

IF StopBtn THEN
    state := 0;
    fault := FALSE;
    washStep := 0;
    washCycles := 0;
    tHeat := T#0s;
    tWash := T#0s;
    tSpin := T#0s;
    tDrain := T#0s;
END_IF;

IF PumpOverload OR MotorOverheat THEN
    fault := TRUE;
END_IF;

IF fault THEN
    state := 90;
END_IF;

CASE state OF
0:
    washStep := 0;
    washCycles := 0;
    tHeat := T#0s;
    tWash := T#0s;
    tSpin := T#0s;
    tDrain := T#0s;
    IF StartBtn THEN
        state := 10;
    END_IF;
10:
    DoorLock := TRUE;
    IF DoorLocked THEN
        state := 20;
    END_IF;
20:
    DoorLock := TRUE;
    DetergentValve := TRUE;
    InletValve := TRUE;
    IF LevelHigh THEN
        InletValve := FALSE;
        DetergentValve := FALSE;
        tHeat := T#0s;
        state := 30;
    END_IF;
30:
    DoorLock := TRUE;
    IF LevelLow THEN
        Heater := TRUE;
        tHeat := tHeat + T#1s;
        IF tHeat >= T#60s THEN
            Heater := FALSE;
            tWash := T#0s;
            washStep := 0;
            washCycles := 0;
            state := 40;
        END_IF;
    ELSE
        Heater := FALSE;
    END_IF;
40:
    DoorLock := TRUE;
    tWash := tWash + T#1s;
    CASE washStep OF
    0:
        DrumFwd := TRUE;
        IF tWash >= T#3s THEN
            washStep := 1;
            tWash := T#0s;
        END_IF;
    1:
        IF tWash >= T#1s THEN
            washStep := 2;
            tWash := T#0s;
        END_IF;
    2:
        DrumRev := TRUE;
        IF tWash >= T#3s THEN
            washStep := 3;
            tWash := T#0s;
        END_IF;
    3:
        IF tWash >= T#1s THEN
            washCycles := washCycles + 1;
            IF washCycles >= 3 THEN
                state := 50;
                tWash := T#0s;
            ELSE
                washStep := 0;
                tWash := T#0s;
            END_IF;
        END_IF;
    END_CASE;
50:
    DoorLock := TRUE;
    DrainPump := TRUE;
    tDrain := tDrain + T#1s;
    IF ((LevelLow AND (tDrain >= T#5s)) OR (tDrain >= T#30s)) THEN
        DrainPump := FALSE;
        tSpin := T#0s;
        state := 60;
    END_IF;
60:
    DoorLock := TRUE;
    IF NOT DoorLocked THEN
        DrumFwd := FALSE;
        DrumRev := FALSE;
        DrainPump := FALSE;
        state := 90;
    ELSE
        DrainPump := TRUE;
        DrumFwd := TRUE;
        tSpin := tSpin + T#1s;
        IF tSpin >= T#120s THEN
            DrumFwd := FALSE;
            DrainPump := FALSE;
            state := 70;
        END_IF;
    END_IF;
70:
    state := 0;
90:
    AlarmLamp := TRUE;
    IF StopBtn AND NOT (PumpOverload OR MotorOverheat) THEN
        fault := FALSE;
        state := 0;
    END_IF;
ELSE
    state := 90;
END_CASE;
END_PROGRAM