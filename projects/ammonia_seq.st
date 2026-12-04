PROGRAM AmmoniaSeq
VAR
    state : INT := 0;
    BedTemp : REAL;
    SysPress : REAL;
    H2N2 : REAL;
    CompressorRun : BOOL;
    PurgeDone : BOOL;
    StartBtn : BOOL;
    StopBtn : BOOL;
    FeedValve : BOOL;
    QuenchValve : BOOL;
    VentValve : BOOL;
    ESD_Trip : BOOL;
    AlarmHorn : BOOL;
    pressET : TIME;
    pressQ : BOOL;
    faultBed : BOOL;
    faultPress : BOOL;
    faultComp : BOOL;
    activeFault : BOOL;
END_VAR
    faultBed := BedTemp > 530.0;
    IF SysPress > 15.0 THEN
        IF pressET < T#10s THEN
            pressET := pressET + T#10ms;
        ELSE
            pressQ := TRUE;
        END_IF;
    ELSE
        pressET := T#0s;
        pressQ := FALSE;
    END_IF;
    faultPress := pressQ;
    faultComp := (state >= 2) AND (state <= 5) AND NOT CompressorRun;
    activeFault := faultBed OR faultPress OR faultComp;
    IF activeFault THEN
        ESD_Trip := TRUE;
    END_IF;
    IF ESD_Trip THEN
        state := 0;
    END_IF;
    IF (state = 0) AND (NOT activeFault) AND StopBtn THEN
        ESD_Trip := FALSE;
    END_IF;
    FeedValve := FALSE;
    QuenchValve := FALSE;
    VentValve := FALSE;
    CASE state OF
        0:
            VentValve := TRUE;
            IF StartBtn AND NOT ESD_Trip THEN
                state := 1;
            END_IF;
        1:
            VentValve := TRUE;
            IF PurgeDone THEN
                state := 2;
            END_IF;
            IF StopBtn THEN state := 6; END_IF;
        2:
            IF SysPress >= 8.0 THEN
                state := 3;
            END_IF;
            IF StopBtn THEN state := 6; END_IF;
        3:
            IF BedTemp >= 420.0 THEN
                state := 4;
            END_IF;
            IF StopBtn THEN state := 6; END_IF;
        4:
            IF PurgeDone THEN
                FeedValve := TRUE;
                state := 5;
            END_IF;
            IF StopBtn THEN state := 6; END_IF;
        5:
            FeedValve := TRUE;
            IF BedTemp > 450.0 THEN
                QuenchValve := TRUE;
            END_IF;
            IF StopBtn THEN state := 6; END_IF;
        6:
            VentValve := TRUE;
            state := 0;
        ELSE
            state := 0;
    END_CASE;
    IF SysPress > 12.0 THEN
        VentValve := TRUE;
    END_IF;
    IF (NOT PurgeDone) OR ESD_Trip THEN
        FeedValve := FALSE;
    END_IF;
    AlarmHorn := (H2N2 < 2.0) OR (H2N2 > 3.2);
END_PROGRAM