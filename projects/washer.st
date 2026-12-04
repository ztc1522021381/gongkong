PROGRAM Washer
VAR
    DoorLocked : BOOL;
    LevelLow : BOOL;
    LevelHigh : BOOL;
    PumpOverload : BOOL;
    MotorOverheat : BOOL;
    StartBtn : BOOL;
    StopBtn : BOOL;
    InletValve : BOOL;
    DrainPump : BOOL;
    DrumFwd : BOOL;
    DrumRev : BOOL;
    Heater : BOOL;
    DoorLock : BOOL;
    DetergentValve : BOOL;
    AlarmLamp : BOOL;
    state : INT;
    tHeat : INT;
    tWash : INT;
    tSpin : INT;
    wPhase : INT;
    wCnt : INT;
    Fault : BOOL;
END_VAR
InletValve := FALSE;
DrainPump := FALSE;
DrumFwd := FALSE;
DrumRev := FALSE;
Heater := FALSE;
DetergentValve := FALSE;
DoorLock := FALSE;
AlarmLamp := FALSE;
IF PumpOverload OR MotorOverheat THEN
    Fault := TRUE;
END_IF;
IF Fault THEN
    state := 9;
ELSIF StopBtn THEN
    state := 0;
    tHeat := 0; tWash := 0; tSpin := 0; wPhase := 0; wCnt := 0;
END_IF;
CASE state OF
0:
    IF StartBtn AND DoorLocked THEN
        state := 1;
    END_IF;
1:
    DoorLock := TRUE;
    tHeat := 0; tWash := 0; tSpin := 0; wPhase := 0; wCnt := 0;
    IF DoorLocked THEN
        state := 2;
    END_IF;
2:
    DoorLock := TRUE;
    InletValve := TRUE;
    DetergentValve := TRUE;
    IF LevelHigh THEN
        tHeat := 0;
        state := 3;
    END_IF;
3:
    DoorLock := TRUE;
    IF tHeat >= 60 THEN
        Heater := FALSE;
        wPhase := 0; tWash := 0; wCnt := 0;
        state := 4;
    ELSE
        IF LevelLow THEN
            Heater := TRUE;
            tHeat := tHeat + 1;
        END_IF;
    END_IF;
4:
    DoorLock := TRUE;
    tWash := tWash + 1;
    CASE wPhase OF
    0:
        DrumFwd := TRUE;
        IF tWash >= 3 THEN
            tWash := 0; wPhase := 1;
        END_IF;
    1:
        IF tWash >= 1 THEN
            tWash := 0; wPhase := 2;
        END_IF;
    2:
        DrumRev := TRUE;
        IF tWash >= 3 THEN
            tWash := 0; wPhase := 3;
        END_IF;
    3:
        IF tWash >= 1 THEN
            tWash := 0; wPhase := 0;
            wCnt := wCnt + 1;
            IF wCnt >= 3 THEN
                tSpin := 0;
                state := 5;
            END_IF;
        END_IF;
    ELSE
        wPhase := 0;
    END_CASE;
5:
    DoorLock := TRUE;
    DrainPump := TRUE;
    IF NOT LevelLow THEN
        tSpin := 0;
        state := 6;
    END_IF;
6:
    DoorLock := TRUE;
    DrainPump := TRUE;
    IF tSpin >= 120 THEN
        DrumFwd := FALSE;
        DrainPump := FALSE;
        state := 7;
    ELSE
        IF DoorLocked THEN
            DrumFwd := TRUE;
            tSpin := tSpin + 1;
        END_IF;
    END_IF;
7:
    DoorLock := FALSE;
    IF StopBtn OR StartBtn THEN
        state := 0;
    END_IF;
9:
    AlarmLamp := TRUE;
    IF StopBtn THEN
        Fault := FALSE;
        state := 0;
    END_IF;
ELSE
    state := 0;
END_CASE;
END_PROGRAM