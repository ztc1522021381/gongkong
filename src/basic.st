PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
    Counter : INT;
END_VAR
    Motor := Start AND NOT Stop;
    IF Motor THEN
        Counter := Counter + 1;
    ELSE
        Counter := 0;
    END_IF;
END_PROGRAM
