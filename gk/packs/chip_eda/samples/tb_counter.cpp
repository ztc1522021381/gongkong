// Independent Verilator testbench for counter.v
#include <cassert>
#include <cstdint>
#include "Vcounter.h"
#include "verilated.h"

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    Vcounter dut;
    dut.rst_n = 0; dut.en = 0; dut.clk = 0; dut.eval();
    dut.clk = 1; dut.eval(); dut.clk = 0; dut.eval();
    assert(dut.count == 0);
    dut.rst_n = 1; dut.en = 1;
    for (int i = 1; i <= 5; ++i) {
        dut.clk = 1; dut.eval();
        dut.clk = 0; dut.eval();
        assert(dut.count == i);
    }
    return 0;
}
