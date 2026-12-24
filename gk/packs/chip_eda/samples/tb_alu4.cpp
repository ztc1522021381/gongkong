// Independent Verilator testbench for alu4.v
#include <cassert>
#include "Valu4.h"
#include "verilated.h"

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    Valu4 dut;
    dut.a = 6; dut.b = 3;
    dut.op = 0; dut.eval(); assert(dut.y == 9);  // add
    dut.op = 1; dut.eval(); assert(dut.y == 3);  // sub
    dut.op = 2; dut.eval(); assert(dut.y == 2);  // and
    dut.op = 3; dut.eval(); assert(dut.y == 7);  // or
    return 0;
}
