; ModuleID = 'C:\Users\15220\AppData\Local\Temp\.tmpVMBmnX\Desktop\DeepSeek\DSH work\plc-lab\src\basic.st.ll'
source_filename = "\\\\?\\E:\\Desktop\\DeepSeek\\DSH work\\plc-lab\\src\\basic.st"
target datalayout = "e-m:w-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"
target triple = "x86_64-pc-windows-msvc"

%Main = type { i8, i8, i8, i16 }

@Main_instance = global %Main zeroinitializer
@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @__unit_basic_st_e33f05cc__ctor, ptr null }]

define void @Main(ptr %0) {
entry:
  %Start = getelementptr inbounds nuw %Main, ptr %0, i32 0, i32 0
  %Stop = getelementptr inbounds nuw %Main, ptr %0, i32 0, i32 1
  %Motor = getelementptr inbounds nuw %Main, ptr %0, i32 0, i32 2
  %Counter = getelementptr inbounds nuw %Main, ptr %0, i32 0, i32 3
  %load_Start = load i8, ptr %Start, align 1
  %1 = icmp ne i8 %load_Start, 0
  %load_Stop = load i8, ptr %Stop, align 1
  %2 = icmp ne i8 %load_Stop, 0
  %tmpVar = xor i1 %2, true
  %3 = and i1 %1, %tmpVar
  %4 = zext i1 %3 to i8
  store i8 %4, ptr %Motor, align 1
  %load_Motor = load i8, ptr %Motor, align 1
  %5 = icmp ne i8 %load_Motor, 0
  br i1 %5, label %condition_body, label %else

condition_body:                                   ; preds = %entry
  %load_Counter = load i16, ptr %Counter, align 2
  %6 = sext i16 %load_Counter to i32
  %tmpVar1 = add i32 %6, 1
  %7 = trunc i32 %tmpVar1 to i16
  store i16 %7, ptr %Counter, align 2
  br label %continue

else:                                             ; preds = %entry
  store i16 0, ptr %Counter, align 2
  br label %continue

continue:                                         ; preds = %else, %condition_body
  ret void
}

define void @Main__ctor(ptr %0) {
entry:
  %self = alloca ptr, align 8
  store ptr %0, ptr %self, align 8
  ret void
}

define void @__unit_basic_st_e33f05cc__ctor() {
entry:
  call void @Main__ctor(ptr @Main_instance)
  ret void
}
