PROGRAM SortingControl
VAR_INPUT
    PartAtEntry : BOOL;
    PartAtSort : BOOL;
    HeightHigh : BOOL;
    CylUp : BOOL;
    CylDown : BOOL;
    VfdReady : BOOL;
    SafetyDoor : BOOL;
    EStop : BOOL;
    StartBtn : BOOL;
    StopBtn : BOOL;
END_VAR
VAR_OUTPUT
    BeltRun : BOOL;
    CylPushA : BOOL;
    CylPushB : BOOL;
    LampGreen : BOOL;
    LampRed : BOOL;
END_VAR
VAR
    state : INT := 0;
    count : INT := 0;
    E02 : BOOL := FALSE;
    tPos : TIME := T#0s;
    tPush : TIME := T#0s;
    tJam : TIME := T#0s;
END_VAR

// 安全联锁优先级最高：门开或急停拍下立即停带、停缸、红灯
IF (NOT SafetyDoor) OR (NOT EStop) THEN
    state := 90;
END_IF;

// 停止按钮复位整个流程
IF StopBtn THEN
    state := 0;
    count := 0;
    E02 := FALSE;
    tPos := T#0s;
    tPush := T#0s;
    tJam := T#0s;
END_IF;

// 入口堵料：运行态下入口有料持续 5s 未离开 -> E02
IF PartAtEntry AND ((state = 10) OR (state = 20) OR (state = 30) OR (state = 50)) THEN
    tJam := tJam + T#100ms;
    IF tJam >= T#5s THEN
        E02 := TRUE;
        state := 80;
    END_IF;
ELSE
    tJam := T#0s;
END_IF;

CASE state OF
0:  // 待机：启动条件齐全才允许启动
    BeltRun := FALSE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := FALSE;
    LampRed := FALSE;
    tPos := T#0s;
    tPush := T#0s;
    IF StartBtn AND SafetyDoor AND EStop AND VfdReady AND CylDown AND (NOT E02) THEN
        count := 0;
        tJam := T#0s;
        LampGreen := TRUE;
        BeltRun := TRUE;
        state := 10;
    END_IF;

10: // 运行送料，等待入口有料
    BeltRun := TRUE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := TRUE;
    LampRed := FALSE;
    tPos := T#0s;
    tPush := T#0s;
    IF PartAtEntry THEN
        state := 20;
    END_IF;

20: // 入口有料后走带 2s 再停带定位
    BeltRun := TRUE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := TRUE;
    LampRed := FALSE;
    tPos := tPos + T#100ms;
    IF tPos >= T#2s THEN
        tPos := T#0s;
        BeltRun := FALSE;
        state := 30;
    END_IF;

30: // 停带定位：按 HeightHigh 选 A/B 气缸推料
    BeltRun := FALSE;
    LampGreen := TRUE;
    LampRed := FALSE;
    IF PartAtSort THEN
        IF HeightHigh THEN
            CylPushA := TRUE;
            CylPushB := FALSE;
        ELSE
            CylPushA := FALSE;
            CylPushB := TRUE;
        END_IF;
        IF CylUp THEN
            tPush := tPush + T#100ms;
            IF tPush >= T#500ms THEN
                CylPushA := FALSE;
                CylPushB := FALSE;
                tPush := T#0s;
                state := 50;
            END_IF;
        ELSE
            tPush := T#0s;
        END_IF;
    END_IF;

50: // 气缸复位到位后计数 +1，未满 10 件继续
    BeltRun := FALSE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := TRUE;
    LampRed := FALSE;
    IF CylDown THEN
        count := count + 1;
        IF count >= 10 THEN
            state := 60;
        ELSE
            state := 10;
        END_IF;
    END_IF;

60: // 满 10 件停机
    BeltRun := FALSE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := FALSE;
    LampRed := FALSE;

80: // E02 堵料报警，需 StopBtn 复位
    BeltRun := FALSE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := FALSE;
    LampRed := TRUE;

90: // 联锁故障，条件恢复后回待机（需重新按启动）
    BeltRun := FALSE;
    CylPushA := FALSE;
    CylPushB := FALSE;
    LampGreen := FALSE;
    LampRed := TRUE;
    IF SafetyDoor AND EStop THEN
        state := 0;
    END_IF;

ELSE
    state := 0;
END_CASE;
END_PROGRAM