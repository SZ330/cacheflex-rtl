// tb_axi.h - AXI agents for the U50 shell suites.  Port names are selected with macros defined before
// inclusion:  TB_AXIL(sig)  AXI4-Lite control slave of the DUT (driven by AxilMaster)
//             TB_HBM(sig)   AXI4 HBM master port of the DUT (served by AxiMem, which checks protocol)
//             TB_GST(sig)   AXI4 guest slave port of the DUT (driven by AxiGuest)
// TB_DATA_W is the AXI4 data width of the build.
#pragma once
#include "tb_common.h"

namespace tb {

constexpr unsigned DB = TB_DATA_W / 8;

// byte address of beat k of an AXI4 burst (INCR / WRAP; FIXED repeats the first address)
inline uint64_t beat_addr(uint64_t addr, unsigned len, unsigned size, unsigned burst, unsigned k) {
    uint64_t sb = 1ull << size, aligned = addr & ~(sb - 1);
    if (burst == 0) return addr;
    if (burst == 2) {
        uint64_t total = sb * (len + 1), lower = addr & ~(total - 1);
        return lower + ((addr - lower + k * sb) % total);
    }
    return k == 0 ? addr : aligned + k * sb;
}

// Wide data type of the DUT ports for this data width
using Data = VlWide<TB_DATA_W / 32>;

#ifdef TB_AXIL
// ------------------------------------------------------------------ AXI4-Lite master
template <typename D> struct AxilMaster {
    D *d;
    // in-flight single operation
    bool wr_active = false, rd_active = false, aw_done = false, w_done = false;
    uint32_t addr = 0, data = 0, strb = 0xF;
    bool b_seen = false, r_seen = false;
    uint32_t bresp = 0, rresp = 0, rdata = 0;
    explicit AxilMaster(D *dut) : d(dut) {}
    void drive() {
        d->TB_AXIL(awvalid) = wr_active && !aw_done;
        d->TB_AXIL(awaddr) = addr;
        d->TB_AXIL(wvalid) = wr_active && !w_done;
        d->TB_AXIL(wdata) = data;
        d->TB_AXIL(wstrb) = strb;
        d->TB_AXIL(bready) = 1;
        d->TB_AXIL(arvalid) = rd_active && !r_seen && !ar_sent;
        d->TB_AXIL(araddr) = addr;
        d->TB_AXIL(rready) = 1;
    }
    bool ar_sent = false;
    void sample() {
        if (d->TB_AXIL(awvalid) && d->TB_AXIL(awready)) aw_done = true;
        if (d->TB_AXIL(wvalid) && d->TB_AXIL(wready)) w_done = true;
        if (d->TB_AXIL(bvalid) && d->TB_AXIL(bready)) {
            TB_CHECK(wr_active && aw_done && w_done, "B response without a complete write");
            b_seen = true;
            bresp = d->TB_AXIL(bresp);
            wr_active = false;
        }
        if (d->TB_AXIL(arvalid) && d->TB_AXIL(arready)) ar_sent = true;
        if (d->TB_AXIL(rvalid) && d->TB_AXIL(rready)) {
            TB_CHECK(rd_active && ar_sent, "R response without a read");
            r_seen = true;
            rresp = d->TB_AXIL(rresp);
            rdata = d->TB_AXIL(rdata);
            rd_active = false;
        }
    }
    void start_write(uint32_t a, uint32_t v, uint32_t s = 0xF) {
        wr_active = true; aw_done = w_done = b_seen = false; addr = a; data = v; strb = s;
    }
    void start_read(uint32_t a) {
        rd_active = true; ar_sent = r_seen = false; addr = a;
    }
};
#endif

#ifdef TB_HBM
// ------------------------------------------------------------------ AXI4 slave memory (HBM model)
template <typename D> struct AxiMem {
    D *d;
    Memory mem;
    std::mt19937 rng;
    uint64_t win_lo, win_hi;   // legal HBM device byte range [win_lo, win_hi)
    unsigned ready_pct = 70;   // per-channel READY probability
    unsigned resp_delay = 3;   // max extra cycles before B / R
    bool stall_b = false, stall_r = false, stall_aw = false;
    uint64_t err_lo = 1, err_hi = 0;   // SLVERR for bursts starting in [err_lo, err_hi)
    std::vector<std::string> errors;   // protocol violations seen at the HBM port
    struct Req { uint64_t addr; unsigned len, size, burst; uint32_t id; unsigned beat; uint64_t due; bool err; };
    std::deque<Req> aw_q, ar_q;
    struct B { uint32_t id, resp; uint64_t due; };
    std::deque<B> b_q;
    bool b_shown = false, r_shown = false;
    uint64_t now = 0, aw_count = 0, ar_count = 0, w_beats = 0, b_count = 0, r_bursts = 0, zero_strb_beats = 0;
    uint64_t wstrb_bytes = 0, ar_bytes = 0;
    std::vector<uint64_t> aw_addrs, ar_addrs;
    // AXI4 handshake rule: once VALID is asserted it stays asserted, payload stable, until READY
    struct Hold { bool on = false; uint64_t addr = 0; unsigned len = 0; bool last = false; };
    Hold aw_hold, ar_hold, w_hold;

    AxiMem(D *dut, uint64_t lo, uint64_t hi, uint32_t seed) : d(dut), rng(seed), win_lo(lo), win_hi(hi) {}

    bool coin() { return ready_pct >= 100 || (rng() % 100) < ready_pct; }
    unsigned delay() { return resp_delay ? rng() % (resp_delay + 1) : 0; }

    static uint64_t beat_addr(const Req &q, unsigned k) { return tb::beat_addr(q.addr, q.len, q.size, q.burst, k); }

    void check_req(const Req &q, const char *ch) {
        uint64_t sb = 1ull << q.size, nbytes = sb * (q.len + 1);
        uint64_t lo = q.burst == 2 ? (q.addr & ~(nbytes - 1)) : q.addr;
        uint64_t hi = (q.burst == 2 ? lo : (q.addr & ~(sb - 1))) + nbytes - 1;
        if (sb > DB) errors.push_back(fmt("%s size %u wider than bus", ch, q.size));
        if (q.burst != 1 && q.burst != 2) errors.push_back(fmt("%s burst %u", ch, q.burst));
        if (lo < win_lo || hi >= win_hi || hi < lo)
            errors.push_back(fmt("%s 0x%" PRIx64 "+%" PRIu64 " outside the HBM window", ch, q.addr, nbytes));
        if ((lo >> 12) != (hi >> 12)) errors.push_back(fmt("%s 0x%" PRIx64 " crosses 4 KiB", ch, q.addr));
    }

    void drive() {
        d->TB_HBM(awready) = !stall_aw && coin();
        d->TB_HBM(wready) = !aw_q.empty() && coin();
        d->TB_HBM(arready) = coin();
        // B: hold VALID and payload until accepted
        if (!b_shown && !stall_b && !b_q.empty() && b_q.front().due <= now) b_shown = true;
        d->TB_HBM(bvalid) = b_shown;
        d->TB_HBM(bid) = b_shown ? b_q.front().id : 0;
        d->TB_HBM(bresp) = b_shown ? b_q.front().resp : 0;
        if (!r_shown && !stall_r && !ar_q.empty() && ar_q.front().due <= now) r_shown = true;
        d->TB_HBM(rvalid) = r_shown;
        if (r_shown) {
            const Req &q = ar_q.front();
            uint64_t a = beat_addr(q, q.beat), base = a & ~(uint64_t)(DB - 1);
            for (unsigned i = 0; i < DB; i++) wset(d->TB_HBM(rdata), i, mem.rd(base + i));
            d->TB_HBM(rid) = q.id;
            d->TB_HBM(rresp) = q.err ? 2 : 0;
            d->TB_HBM(rlast) = q.beat == q.len;
        } else {
            d->TB_HBM(rlast) = 0;
        }
    }

    void check_hold(Hold &h, bool valid, bool ready, uint64_t addr, unsigned len, bool last, const char *ch) {
        if (h.on && (!valid || addr != h.addr || len != h.len || last != h.last))
            errors.push_back(fmt("%s VALID dropped or payload changed before READY", ch));
        h.on = valid && !ready;
        h.addr = addr; h.len = len; h.last = last;
    }

    void sample() {
        check_hold(aw_hold, d->TB_HBM(awvalid), d->TB_HBM(awready), d->TB_HBM(awaddr), d->TB_HBM(awlen), false, "AW");
        check_hold(ar_hold, d->TB_HBM(arvalid), d->TB_HBM(arready), d->TB_HBM(araddr), d->TB_HBM(arlen), false, "AR");
        check_hold(w_hold, d->TB_HBM(wvalid), d->TB_HBM(wready), 0, 0, d->TB_HBM(wlast), "W");
        if (d->TB_HBM(awvalid) && d->TB_HBM(awready)) {
            Req q{d->TB_HBM(awaddr), d->TB_HBM(awlen), d->TB_HBM(awsize), d->TB_HBM(awburst), (uint32_t)d->TB_HBM(awid), 0, 0, false};
            q.err = q.addr >= err_lo && q.addr < err_hi;
            check_req(q, "AW");
            aw_q.push_back(q);
            aw_addrs.push_back(q.addr);
            aw_count++;
        }
        if (d->TB_HBM(wvalid) && d->TB_HBM(wready)) {
            if (aw_q.empty()) {
                errors.push_back("W beat without an AW");
            } else {
                Req &q = aw_q.front();
                uint64_t a = beat_addr(q, q.beat), base = a & ~(uint64_t)(DB - 1);
                bool any = false;
                for (unsigned i = 0; i < DB; i++) {
                    if (sbit(d->TB_HBM(wstrb), i)) {
                        any = true;
                        wstrb_bytes++;
                        if (base + i < a || base + i >= ((a & ~((1ull << q.size) - 1)) + (1ull << q.size)))
                            errors.push_back(fmt("W strobe on byte %u outside the beat", i));
                        mem.wr(base + i, wbyte(d->TB_HBM(wdata), i));
                    }
                }
                if (!any) zero_strb_beats++;
                bool last = q.beat == q.len;
                if ((bool)d->TB_HBM(wlast) != last) errors.push_back(fmt("WLAST %d at beat %u of %u", (int)d->TB_HBM(wlast), q.beat, q.len + 1));
                w_beats++;
                if (last) {
                    b_q.push_back({q.id, q.err ? 2u : 0u, now + delay()});
                    aw_q.pop_front();
                } else {
                    q.beat++;
                }
            }
        }
        if (d->TB_HBM(bvalid) && d->TB_HBM(bready)) {
            b_q.pop_front();
            b_shown = false;
            b_count++;
        }
        if (d->TB_HBM(arvalid) && d->TB_HBM(arready)) {
            Req q{d->TB_HBM(araddr), d->TB_HBM(arlen), d->TB_HBM(arsize), d->TB_HBM(arburst), (uint32_t)d->TB_HBM(arid), 0, 0, false};
            q.err = q.addr >= err_lo && q.addr < err_hi;
            q.due = now + delay();
            check_req(q, "AR");
            ar_bytes += (uint64_t)(q.len + 1) << q.size;
            ar_q.push_back(q);
            ar_addrs.push_back(q.addr);
            ar_count++;
        }
        if (d->TB_HBM(rvalid) && d->TB_HBM(rready)) {
            Req &q = ar_q.front();
            r_shown = false;
            if (q.beat == q.len) {
                ar_q.pop_front();
                r_bursts++;
            } else {
                q.beat++;
                q.due = now + (rng() % 2);
            }
        }
        now++;
    }
    bool quiet() const { return aw_q.empty() && ar_q.empty() && b_q.empty(); }
};
#endif

#ifdef TB_GST
// ------------------------------------------------------------------ AXI4 guest master (guard suite)
template <typename D> struct AxiGuest {
    D *d;
    std::mt19937 rng;
    struct Op { bool write; uint64_t addr; unsigned len, size, burst; std::vector<uint8_t> data; std::vector<bool> strb; int bad_wlast_beat; };
    std::deque<Op> ops;          // requests to issue (address channel)
    std::deque<Op> wdata;        // write bursts whose data still has to be sent
    unsigned wbeat = 0;
    unsigned w_hold = 0;         // stop sending W after this many beats (0 = never)
    unsigned w_sent_total = 0;
    std::vector<uint32_t> bresps;
    std::vector<std::vector<uint8_t>> rdata;
    std::vector<uint32_t> rresps;
    std::vector<uint8_t> cur_r;
    uint32_t cur_rresp = 0;
    unsigned valid_pct = 100;
    AxiGuest(D *dut, uint32_t seed) : d(dut), rng(seed) {}
    bool coin() { return valid_pct >= 100 || (rng() % 100) < valid_pct; }
    bool aw_shown = false, ar_shown = false, w_shown = false;

    void write(uint64_t a, unsigned len, unsigned size, unsigned burst, const std::vector<uint8_t> &bytes,
               int bad_wlast_beat = -1) {
        Op o{true, a, len, size, burst, bytes, std::vector<bool>(bytes.size(), true), bad_wlast_beat};
        ops.push_back(o);
        wdata.push_back(o);
    }
    void read(uint64_t a, unsigned len, unsigned size, unsigned burst) {
        ops.push_back(Op{false, a, len, size, burst, {}, {}, -1});
    }
    // byte lane i of beat k: address and payload byte (bytes[k * 2^size + addr % 2^size])
    static bool lane(const Op &w, unsigned k, unsigned i, uint64_t &ba, uint8_t &v) {
        uint64_t sb = 1ull << w.size, a = beat_addr(w.addr, w.len, w.size, w.burst, k);
        uint64_t base = a & ~(uint64_t)(DB - 1);
        ba = base + i;
        if (ba < a || ba >= (a & ~(sb - 1)) + sb) return false;
        uint64_t off = k * sb + (ba & (sb - 1));
        v = off < w.data.size() ? w.data[off] : 0;
        return true;
    }
    // what a write burst leaves in (guest-addressed) memory if every beat lands
    static void apply(Memory &m, const Op &w, unsigned beats = ~0u) {
        for (unsigned k = 0; k <= w.len && k < beats; k++)
            for (unsigned i = 0; i < DB; i++) {
                uint64_t ba; uint8_t v;
                if (lane(w, k, i, ba, v)) m.wr(ba, v);
            }
    }
    // the guest was reset: forget everything in flight
    void reset() {
        ops.clear(); wdata.clear(); wbeat = 0; w_sent_total = 0; aw_shown = ar_shown = w_shown = false;
        cur_r.clear(); cur_rresp = 0;
    }
    void drive() {
        bool have = !ops.empty();
        const Op *o = have ? &ops.front() : nullptr;
        if (!aw_shown && have && o->write && coin()) aw_shown = true;
        if (!ar_shown && have && !o->write && coin()) ar_shown = true;
        d->TB_GST(awvalid) = aw_shown;
        d->TB_GST(arvalid) = ar_shown;
        if (have) {
            d->TB_GST(awaddr) = o->addr; d->TB_GST(awlen) = o->len; d->TB_GST(awsize) = o->size;
            d->TB_GST(awburst) = o->burst; d->TB_GST(awid) = 0; d->TB_GST(awcache) = 3; d->TB_GST(awprot) = 0;
            d->TB_GST(araddr) = o->addr; d->TB_GST(arlen) = o->len; d->TB_GST(arsize) = o->size;
            d->TB_GST(arburst) = o->burst; d->TB_GST(arid) = 0; d->TB_GST(arcache) = 3; d->TB_GST(arprot) = 0;
        }
        bool can_w = !wdata.empty() && (w_hold == 0 || w_sent_total < w_hold);
        if (!w_shown && can_w && coin()) w_shown = true;
        d->TB_GST(wvalid) = w_shown;
        if (w_shown) {
            const Op &w = wdata.front();
            uint64_t s = 0;
            for (unsigned i = 0; i < DB; i++) {
                uint64_t ba; uint8_t v = 0;
                bool in = lane(w, wbeat, i, ba, v);
                wset(d->TB_GST(wdata), i, in ? v : 0);
                if (in) s |= 1ull << i;
            }
            d->TB_GST(wstrb) = (std::remove_reference_t<decltype(d->TB_GST(wstrb))>)s;
            bool last = wbeat == w.len;
            if ((int)wbeat == w.bad_wlast_beat) last = !last;
            d->TB_GST(wlast) = last;
        }
        d->TB_GST(bready) = 1;
        d->TB_GST(rready) = 1;
    }
    void sample() {
        if (d->TB_GST(awvalid) && d->TB_GST(awready)) { aw_shown = false; ops.pop_front(); }
        else if (d->TB_GST(arvalid) && d->TB_GST(arready)) { ar_shown = false; ops.pop_front(); }
        if (d->TB_GST(wvalid) && d->TB_GST(wready)) {
            w_shown = false;
            w_sent_total++;
            if (wbeat == wdata.front().len) { wdata.pop_front(); wbeat = 0; }
            else wbeat++;
        }
        if (d->TB_GST(bvalid) && d->TB_GST(bready)) bresps.push_back(d->TB_GST(bresp));
        if (d->TB_GST(rvalid) && d->TB_GST(rready)) {
            for (unsigned i = 0; i < DB; i++) cur_r.push_back(wbyte(d->TB_GST(rdata), i));
            cur_rresp |= d->TB_GST(rresp);
            if (d->TB_GST(rlast)) { rdata.push_back(cur_r); rresps.push_back(cur_rresp); cur_r.clear(); cur_rresp = 0; }
        }
    }
};
#endif

}  // namespace tb
