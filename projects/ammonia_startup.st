(* 合成氨装置 开车顺控+安全联锁(阈值+锁存,无PID) 扫描周期10ms; 超压10s用1000周期计数; state:0停车 1置换 2升压 3升温 4投料 5正常 6ESD *)
PROGRAM AmmoniaStartup
VAR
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
    state : INT;
    PressHi : BOOL;
    PressHiCnt : INT;
END_VAR

    IF BedTemp > 530.0 THEN
        ESD_Trip := TRUE;
    END_IF;
    PressHi := SysPress > 15.0;
    IF PressHi THEN
        IF PressHiCnt < 1000 THEN
            PressHiCnt := PressHiCnt + 1;
        END_IF;
    ELSE
        PressHiCnt := 0;
    END_IF;
    IF PressHiCnt >= 1000 THEN
        ESD_Trip := TRUE;
    END_IF;
    IF (state >= 3) AND (state <= 5) AND (NOT CompressorRun) THEN
        ESD_Trip := TRUE;
    END_IF;
    IF StopBtn AND (BedTemp <= 530.0) AND (SysPress <= 15.0) THEN
        ESD_Trip := FALSE;
        PressHiCnt := 0;
    END_IF;

    IF ESD_Trip THEN
        state := 6;
        FeedValve := FALSE;
        QuenchValve := FALSE;
        VentValve := TRUE;
    ELSE
        IF StopBtn THEN
            state := 0;
        END_IF;
        CASE state OF
        0:
            FeedValve := FALSE;
            VentValve := TRUE;
            QuenchValve := FALSE;
            IF StartBtn THEN
                state := 1;
            END_IF;
        1:
            FeedValve := FALSE;
            VentValve := TRUE;
            QuenchValve := FALSE;
            IF PurgeDone THEN
                state := 2;
            END_IF;
        2:
            FeedValve := FALSE;
            VentValve := FALSE;
            QuenchValve := FALSE;
            IF SysPress >= 8.0 THEN
                state := 3;
            END_IF;
        3:
            FeedValve := FALSE;
            VentValve := FALSE;
            QuenchValve := FALSE;
            IF BedTemp >= 420.0 THEN
                state := 4;
            END_IF;
        4:
            IF PurgeDone THEN
                FeedValve := TRUE;
                VentValve := FALSE;
                QuenchValve := FALSE;
                state := 5;
            ELSE
                FeedValve := FALSE;
                VentValve := TRUE;
                QuenchValve := FALSE;
                state := 1;
            END_IF;
        5:
            IF PurgeDone THEN
                FeedValve := TRUE;
            ELSE
                FeedValve := FALSE;
                VentValve := TRUE;
                state := 1;
            END_IF;
            QuenchValve := FALSE;
        6:
            FeedValve := FALSE;
            QuenchValve := FALSE;
            VentValve := TRUE;
        ELSE
            state := 0;
        END_CASE;
        IF state = 5 THEN
            IF BedTemp > 500.0 THEN
                QuenchValve := TRUE;
            ELSE
                QuenchValve := FALSE;
            END_IF;
            IF SysPress > 12.0 THEN
                VentValve := TRUE;
            END_IF;
        END_IF;
    END_IF;

    IF SysPress > 12.0 THEN
        VentValve := TRUE;
    END_IF;
    IF ESD_Trip THEN
        FeedValve := FALSE;
        VentValve := TRUE;
    END_IF;
    IF NOT PurgeDone THEN
        FeedValve := FALSE;
    END_IF;
    AlarmHorn := ESD_Trip OR (H2N2 < 2.0) OR (H2N2 > 3.2);
END_PROGRAM