// tb_cattrip.cpp - cf_u50_cattrip_safe in both build modes (build define TB_HAS_HBM_IP).
//   HAS_HBM_IP = 1: HBM_CATTRIP_LS = DRAM_0_STAT_CATTRIP | DRAM_1_STAT_CATTRIP (UG1371 HBM catastrophic trip)
//   HAS_HBM_IP = 0: HBM_CATTRIP_LS is driven low (never floating) whatever the unconnected status inputs do.
// The "never floating" half is also audited statically by fpga/u50/scripts/audit_xdc_cattrip.py.
#include "Vcf_u50_cattrip_safe.h"
#include "tb_common.h"

using namespace tb;

namespace {

struct C {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_cattrip_safe> d{new Vcf_u50_cattrip_safe{ctx.get()}};
    ~C() { d->final(); }
    bool out(bool a, bool b) {
        d->dram_0_stat_cattrip = a;
        d->dram_1_stat_cattrip = b;
        d->eval();
        return d->hbm_cattrip_ls;
    }
};

TB_TEST(truth_table) {
    C c;
    for (int v = 0; v < 4; v++) {
        bool a = v & 1, b = v & 2;
        bool want = TB_HAS_HBM_IP ? (a || b) : false;
        TB_EQ(c.out(a, b), want, fmt("HAS_HBM_IP=%d dram_0=%d dram_1=%d", TB_HAS_HBM_IP, a, b).c_str());
    }
}

TB_TEST(follows_every_toggle) {
    C c;
    std::mt19937 rng(TB_HAS_HBM_IP + 11);
    for (int i = 0; i < 1000; i++) {
        bool a = rng() & 1, b = rng() & 1;
        TB_EQ(c.out(a, b), TB_HAS_HBM_IP ? (a || b) : false, "combinational, no latch");
    }
}

}  // namespace

int main(int argc, char **argv) {
    Verilated::commandArgs(1, argv);
    return run_main(argc, argv);
}
