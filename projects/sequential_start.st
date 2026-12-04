PROGRAM SequentialStart
VAR
    Start : BOOL;
    Stop : BOOL;
    Motor1 : BOOL;
    Motor2 : BOOL;
    CycleCnt : INT;
    DelayDone : BOOL;
END_VAR

    (* 10 ms per scan; 20 cycles = 200 ms *)
    IF Stop THEN
        CycleCnt := 0;
        DelayDone := FALSE;
    ELSIF Motor1 THEN
        IF CycleCnt < 20 THEN
            CycleCnt := CycleCnt + 1;
        END_IF;
        IF CycleCnt >= 20 THEN
            DelayDone := TRUE;
        END_IF;
    ELSE
        CycleCnt := 0;
        DelayDone := FALSE;
    END_IF;

    IF Stop THEN
        Motor1 := FALSE;
        Motor2 := FALSE;
    ELSIF Start THEN
        Motor1 := TRUE;
        IF DelayDone THEN
            Motor2 := TRUE;
        END_IF;
    END_IF;
END_PROGRAM
