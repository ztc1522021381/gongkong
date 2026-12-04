; ModuleID = 'C:\Users\15220\AppData\Local\Temp\.tmpU3pE3a\Desktop\DeepSeek\DSH work\plc-lab\projects\washer.st.ll'
source_filename = "\\\\?\\E:\\Desktop\\DeepSeek\\DSH work\\plc-lab\\projects\\washer.st"
target datalayout = "e-m:w-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"
target triple = "x86_64-pc-windows-msvc"

%Washer = type { i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i8, i16, i16, i16, i16, i16, i16, i8 }

@Washer_instance = global %Washer zeroinitializer
@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @__unit_washer_st_89d7bb77__ctor, ptr null }]

define void @Washer(ptr %0) {
entry:
  %DoorLocked = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 0
  %LevelLow = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 1
  %LevelHigh = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 2
  %PumpOverload = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 3
  %MotorOverheat = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 4
  %StartBtn = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 5
  %StopBtn = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 6
  %InletValve = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 7
  %DrainPump = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 8
  %DrumFwd = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 9
  %DrumRev = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 10
  %Heater = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 11
  %DoorLock = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 12
  %DetergentValve = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 13
  %AlarmLamp = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 14
  %state = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 15
  %tHeat = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 16
  %tWash = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 17
  %tSpin = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 18
  %wPhase = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 19
  %wCnt = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 20
  %Fault = getelementptr inbounds nuw %Washer, ptr %0, i32 0, i32 21
  store i8 0, ptr %InletValve, align 1
  store i8 0, ptr %DrainPump, align 1
  store i8 0, ptr %DrumFwd, align 1
  store i8 0, ptr %DrumRev, align 1
  store i8 0, ptr %Heater, align 1
  store i8 0, ptr %DetergentValve, align 1
  store i8 0, ptr %DoorLock, align 1
  store i8 0, ptr %AlarmLamp, align 1
  %load_PumpOverload = load i8, ptr %PumpOverload, align 1
  %1 = icmp ne i8 %load_PumpOverload, 0
  %load_MotorOverheat = load i8, ptr %MotorOverheat, align 1
  %2 = icmp ne i8 %load_MotorOverheat, 0
  %3 = or i1 %1, %2
  %4 = zext i1 %3 to i8
  %5 = icmp ne i8 %4, 0
  br i1 %5, label %condition_body, label %continue

condition_body:                                   ; preds = %entry
  store i8 1, ptr %Fault, align 1
  br label %continue

continue:                                         ; preds = %condition_body, %entry
  %load_Fault = load i8, ptr %Fault, align 1
  %6 = icmp ne i8 %load_Fault, 0
  br i1 %6, label %condition_body2, label %else

condition_body2:                                  ; preds = %continue
  store i16 9, ptr %state, align 2
  br label %continue1

else:                                             ; preds = %continue
  %load_StopBtn = load i8, ptr %StopBtn, align 1
  %7 = icmp ne i8 %load_StopBtn, 0
  br i1 %7, label %condition_body4, label %continue3

continue1:                                        ; preds = %continue3, %condition_body2
  %load_state = load i16, ptr %state, align 2
  switch i16 %load_state, label %else6 [
    i16 0, label %case
    i16 1, label %case9
    i16 2, label %case13
    i16 3, label %case16
    i16 4, label %case24
    i16 5, label %case53
    i16 6, label %case58
    i16 7, label %case68
    i16 9, label %case73
  ]

condition_body4:                                  ; preds = %else
  store i16 0, ptr %state, align 2
  store i16 0, ptr %tHeat, align 2
  store i16 0, ptr %tWash, align 2
  store i16 0, ptr %tSpin, align 2
  store i16 0, ptr %wPhase, align 2
  store i16 0, ptr %wCnt, align 2
  br label %continue3

continue3:                                        ; preds = %condition_body4, %else
  br label %continue1

case:                                             ; preds = %continue1
  %load_StartBtn = load i8, ptr %StartBtn, align 1
  %8 = icmp ne i8 %load_StartBtn, 0
  %load_DoorLocked = load i8, ptr %DoorLocked, align 1
  %9 = icmp ne i8 %load_DoorLocked, 0
  %10 = and i1 %8, %9
  %11 = zext i1 %10 to i8
  %12 = icmp ne i8 %11, 0
  br i1 %12, label %condition_body8, label %continue7

case9:                                            ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  store i16 0, ptr %tHeat, align 2
  store i16 0, ptr %tWash, align 2
  store i16 0, ptr %tSpin, align 2
  store i16 0, ptr %wPhase, align 2
  store i16 0, ptr %wCnt, align 2
  %load_DoorLocked11 = load i8, ptr %DoorLocked, align 1
  %13 = icmp ne i8 %load_DoorLocked11, 0
  br i1 %13, label %condition_body12, label %continue10

case13:                                           ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  store i8 1, ptr %InletValve, align 1
  store i8 1, ptr %DetergentValve, align 1
  %load_LevelHigh = load i8, ptr %LevelHigh, align 1
  %14 = icmp ne i8 %load_LevelHigh, 0
  br i1 %14, label %condition_body15, label %continue14

case16:                                           ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  %load_tHeat = load i16, ptr %tHeat, align 2
  %15 = sext i16 %load_tHeat to i32
  %tmpVar = icmp sge i32 %15, 60
  %16 = zext i1 %tmpVar to i8
  %17 = icmp ne i8 %16, 0
  br i1 %17, label %condition_body19, label %else17

case24:                                           ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  %load_tWash = load i16, ptr %tWash, align 2
  %18 = sext i16 %load_tWash to i32
  %tmpVar25 = add i32 %18, 1
  %19 = trunc i32 %tmpVar25 to i16
  store i16 %19, ptr %tWash, align 2
  %load_wPhase = load i16, ptr %wPhase, align 2
  switch i16 %load_wPhase, label %else27 [
    i16 0, label %case28
    i16 1, label %case33
    i16 2, label %case38
    i16 3, label %case43
  ]

case53:                                           ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  store i8 1, ptr %DrainPump, align 1
  %load_LevelLow55 = load i8, ptr %LevelLow, align 1
  %20 = icmp ne i8 %load_LevelLow55, 0
  %tmpVar56 = xor i1 %20, true
  br i1 %tmpVar56, label %condition_body57, label %continue54

case58:                                           ; preds = %continue1
  store i8 1, ptr %DoorLock, align 1
  store i8 1, ptr %DrainPump, align 1
  %load_tSpin = load i16, ptr %tSpin, align 2
  %21 = sext i16 %load_tSpin to i32
  %tmpVar61 = icmp sge i32 %21, 120
  %22 = zext i1 %tmpVar61 to i8
  %23 = icmp ne i8 %22, 0
  br i1 %23, label %condition_body62, label %else59

case68:                                           ; preds = %continue1
  store i8 0, ptr %DoorLock, align 1
  %load_StopBtn70 = load i8, ptr %StopBtn, align 1
  %24 = icmp ne i8 %load_StopBtn70, 0
  %load_StartBtn71 = load i8, ptr %StartBtn, align 1
  %25 = icmp ne i8 %load_StartBtn71, 0
  %26 = or i1 %24, %25
  %27 = zext i1 %26 to i8
  %28 = icmp ne i8 %27, 0
  br i1 %28, label %condition_body72, label %continue69

case73:                                           ; preds = %continue1
  store i8 1, ptr %AlarmLamp, align 1
  %load_StopBtn75 = load i8, ptr %StopBtn, align 1
  %29 = icmp ne i8 %load_StopBtn75, 0
  br i1 %29, label %condition_body76, label %continue74

else6:                                            ; preds = %continue1
  store i16 0, ptr %state, align 2
  br label %continue5

continue5:                                        ; preds = %continue74, %continue69, %continue60, %continue54, %continue26, %continue18, %continue14, %continue10, %continue7, %else6
  ret void

condition_body8:                                  ; preds = %case
  store i16 1, ptr %state, align 2
  br label %continue7

continue7:                                        ; preds = %condition_body8, %case
  br label %continue5

condition_body12:                                 ; preds = %case9
  store i16 2, ptr %state, align 2
  br label %continue10

continue10:                                       ; preds = %condition_body12, %case9
  br label %continue5

condition_body15:                                 ; preds = %case13
  store i16 0, ptr %tHeat, align 2
  store i16 3, ptr %state, align 2
  br label %continue14

continue14:                                       ; preds = %condition_body15, %case13
  br label %continue5

condition_body19:                                 ; preds = %case16
  store i8 0, ptr %Heater, align 1
  store i16 0, ptr %wPhase, align 2
  store i16 0, ptr %tWash, align 2
  store i16 0, ptr %wCnt, align 2
  store i16 4, ptr %state, align 2
  br label %continue18

else17:                                           ; preds = %case16
  %load_LevelLow = load i8, ptr %LevelLow, align 1
  %30 = icmp ne i8 %load_LevelLow, 0
  br i1 %30, label %condition_body21, label %continue20

continue18:                                       ; preds = %continue20, %condition_body19
  br label %continue5

condition_body21:                                 ; preds = %else17
  store i8 1, ptr %Heater, align 1
  %load_tHeat22 = load i16, ptr %tHeat, align 2
  %31 = sext i16 %load_tHeat22 to i32
  %tmpVar23 = add i32 %31, 1
  %32 = trunc i32 %tmpVar23 to i16
  store i16 %32, ptr %tHeat, align 2
  br label %continue20

continue20:                                       ; preds = %condition_body21, %else17
  br label %continue18

case28:                                           ; preds = %case24
  store i8 1, ptr %DrumFwd, align 1
  %load_tWash30 = load i16, ptr %tWash, align 2
  %33 = sext i16 %load_tWash30 to i32
  %tmpVar31 = icmp sge i32 %33, 3
  %34 = zext i1 %tmpVar31 to i8
  %35 = icmp ne i8 %34, 0
  br i1 %35, label %condition_body32, label %continue29

case33:                                           ; preds = %case24
  %load_tWash35 = load i16, ptr %tWash, align 2
  %36 = sext i16 %load_tWash35 to i32
  %tmpVar36 = icmp sge i32 %36, 1
  %37 = zext i1 %tmpVar36 to i8
  %38 = icmp ne i8 %37, 0
  br i1 %38, label %condition_body37, label %continue34

case38:                                           ; preds = %case24
  store i8 1, ptr %DrumRev, align 1
  %load_tWash40 = load i16, ptr %tWash, align 2
  %39 = sext i16 %load_tWash40 to i32
  %tmpVar41 = icmp sge i32 %39, 3
  %40 = zext i1 %tmpVar41 to i8
  %41 = icmp ne i8 %40, 0
  br i1 %41, label %condition_body42, label %continue39

case43:                                           ; preds = %case24
  %load_tWash45 = load i16, ptr %tWash, align 2
  %42 = sext i16 %load_tWash45 to i32
  %tmpVar46 = icmp sge i32 %42, 1
  %43 = zext i1 %tmpVar46 to i8
  %44 = icmp ne i8 %43, 0
  br i1 %44, label %condition_body47, label %continue44

else27:                                           ; preds = %case24
  store i16 0, ptr %wPhase, align 2
  br label %continue26

continue26:                                       ; preds = %continue44, %continue39, %continue34, %continue29, %else27
  br label %continue5

condition_body32:                                 ; preds = %case28
  store i16 0, ptr %tWash, align 2
  store i16 1, ptr %wPhase, align 2
  br label %continue29

continue29:                                       ; preds = %condition_body32, %case28
  br label %continue26

condition_body37:                                 ; preds = %case33
  store i16 0, ptr %tWash, align 2
  store i16 2, ptr %wPhase, align 2
  br label %continue34

continue34:                                       ; preds = %condition_body37, %case33
  br label %continue26

condition_body42:                                 ; preds = %case38
  store i16 0, ptr %tWash, align 2
  store i16 3, ptr %wPhase, align 2
  br label %continue39

continue39:                                       ; preds = %condition_body42, %case38
  br label %continue26

condition_body47:                                 ; preds = %case43
  store i16 0, ptr %tWash, align 2
  store i16 0, ptr %wPhase, align 2
  %load_wCnt = load i16, ptr %wCnt, align 2
  %45 = sext i16 %load_wCnt to i32
  %tmpVar48 = add i32 %45, 1
  %46 = trunc i32 %tmpVar48 to i16
  store i16 %46, ptr %wCnt, align 2
  %load_wCnt50 = load i16, ptr %wCnt, align 2
  %47 = sext i16 %load_wCnt50 to i32
  %tmpVar51 = icmp sge i32 %47, 3
  %48 = zext i1 %tmpVar51 to i8
  %49 = icmp ne i8 %48, 0
  br i1 %49, label %condition_body52, label %continue49

continue44:                                       ; preds = %continue49, %case43
  br label %continue26

condition_body52:                                 ; preds = %condition_body47
  store i16 0, ptr %tSpin, align 2
  store i16 5, ptr %state, align 2
  br label %continue49

continue49:                                       ; preds = %condition_body52, %condition_body47
  br label %continue44

condition_body57:                                 ; preds = %case53
  store i16 0, ptr %tSpin, align 2
  store i16 6, ptr %state, align 2
  br label %continue54

continue54:                                       ; preds = %condition_body57, %case53
  br label %continue5

condition_body62:                                 ; preds = %case58
  store i8 0, ptr %DrumFwd, align 1
  store i8 0, ptr %DrainPump, align 1
  store i16 7, ptr %state, align 2
  br label %continue60

else59:                                           ; preds = %case58
  %load_DoorLocked64 = load i8, ptr %DoorLocked, align 1
  %50 = icmp ne i8 %load_DoorLocked64, 0
  br i1 %50, label %condition_body65, label %continue63

continue60:                                       ; preds = %continue63, %condition_body62
  br label %continue5

condition_body65:                                 ; preds = %else59
  store i8 1, ptr %DrumFwd, align 1
  %load_tSpin66 = load i16, ptr %tSpin, align 2
  %51 = sext i16 %load_tSpin66 to i32
  %tmpVar67 = add i32 %51, 1
  %52 = trunc i32 %tmpVar67 to i16
  store i16 %52, ptr %tSpin, align 2
  br label %continue63

continue63:                                       ; preds = %condition_body65, %else59
  br label %continue60

condition_body72:                                 ; preds = %case68
  store i16 0, ptr %state, align 2
  br label %continue69

continue69:                                       ; preds = %condition_body72, %case68
  br label %continue5

condition_body76:                                 ; preds = %case73
  store i8 0, ptr %Fault, align 1
  store i16 0, ptr %state, align 2
  br label %continue74

continue74:                                       ; preds = %condition_body76, %case73
  br label %continue5
}

define void @Washer__ctor(ptr %0) {
entry:
  %self = alloca ptr, align 8
  store ptr %0, ptr %self, align 8
  ret void
}

define void @__unit_washer_st_89d7bb77__ctor() {
entry:
  call void @Washer__ctor(ptr @Washer_instance)
  ret void
}
