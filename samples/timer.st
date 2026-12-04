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
    running : BOOL;
END_VAR
    IF NOT IN THEN
        running := FALSE;
        Q := FALSE;
        ET := T#0s;
    ELSE
        running := TRUE;
        IF ET < PT THEN
            ET := ET + T#10ms;
        ELSE
            Q := TRUE;
        END_IF;
    END_IF;
END_FUNCTION_BLOCK

PROGRAM Main
VAR
    Start : BOOL;
    Alarm : BOOL;
    T1 : TON;
END_VAR
    T1(IN := Start, PT := T#40ms);
    Alarm := T1.Q;
END_PROGRAM
