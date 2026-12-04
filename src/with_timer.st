FUNCTION_BLOCK TON
VAR_INPUT
    IN : BOOL;
    PT : TIME;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    ET : TIME;
END_VAR
VAR
    start_time : TIME;
    running : BOOL;
END_VAR

    IF IN AND NOT running THEN
        start_time := ET + T#0s;
        running := TRUE;
    END_IF;
    IF NOT IN THEN
        running := FALSE;
        Q := FALSE;
        ET := T#0s;
    ELSIF running THEN
        ET := ET + T#10ms;
        IF ET >= PT THEN
            Q := TRUE;
        END_IF;
    END_IF;
END_FUNCTION_BLOCK

PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
    Alarm : BOOL;
    T1 : TON;
END_VAR

    Motor := Start AND NOT Stop;
    T1(IN := Motor, PT := T#50ms);
    Alarm := T1.Q;
END_PROGRAM
