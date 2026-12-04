PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
    Alarm : BOOL;
    Timer1 : TON;
    Count1 : CTU;
END_VAR

    Motor := Start AND NOT Stop;
    Timer1(IN := Motor, PT := T#3s);
    Alarm := Timer1.Q;
    Count1(CU := Start, RESET := Stop, PV := 3);
END_PROGRAM
