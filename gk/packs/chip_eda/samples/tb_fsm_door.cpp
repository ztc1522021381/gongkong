// Independent Verilator testbench for fsm_door.v (safety interlock check)
#include <cassert>
#include "Vfsm_door.h"
#include "verilated.h"

static void tick(Vfsm_door& dut) {
    dut.clk = 1; dut.eval();
    dut.clk = 0; dut.eval();
}

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    Vfsm_door dut;
    dut.rst_n = 0; dut.door_locked = 1; dut.start_cmd = 0; dut.stop_cmd = 0; dut.clk = 0;
    tick(dut); assert(dut.motor_on == 0);
    dut.rst_n = 1; dut.start_cmd = 1;
    tick(dut); assert(dut.motor_on == 1);
    // Safety interlock: door opens -> motor MUST turn off
    dut.door_locked = 0; dut.start_cmd = 1;
    tick(dut); assert(dut.motor_on == 0);
    return 0;
}
