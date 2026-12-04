FUNCTION_BLOCK TON
VAR_INPUT
    IN : BOOL;
    PT : TIME;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    ET : TIME;
END_VAR
    IF NOT IN THEN
        Q := FALSE;
        ET := T#0s;
    ELSE
        IF ET < PT THEN
            ET := ET + T#10ms;
        ELSE
            Q := TRUE;
        END_IF;
    END_IF;
END_FUNCTION_BLOCK

PROGRAM Main
VAR
    Start  : BOOL;
    Stop   : BOOL;
    Motor1 : BOOL;
    Motor2 : BOOL;
    Motor3 : BOOL;
    run    : BOOL;
    T2     : TON;
    T3     : TON;
END_VAR
    IF Stop THEN
        run := FALSE;
    ELSIF Start THEN
        run := TRUE;
    END_IF;

    Motor1 := run AND NOT Stop;
    T2(IN := Motor1, PT := T#200ms);
    Motor2 := T2.Q AND NOT Stop;
    T3(IN := Motor2, PT := T#200ms);
    Motor3 := T3.Q AND NOT Stop;
END_PROGRAM