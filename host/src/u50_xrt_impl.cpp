/*
 * u50_xrt_impl.cpp - Flow A backend on the XRT native C++ API (built only with U50_WITH_XRT=1).
 *
 * Register access goes through xrt::ip (legal for ap_ctrl_none kernels, HOST_REG_BASE 0x0000; with
 * flow=hs|chain the map sits at HOST_REG_BASE 0x0100 behind the XRT AP_CTRL block).  Guest DRAM is
 * backed by one xrt::bo per HBM pseudo-channel PC0..PC7 (memory_map.u50_hbm_mapping); every BO's
 * device address must equal window_base + pc * 256 MiB or the access fails closed (U50-B07 verifies
 * the real shell aperture).  This file is not exercised on hosts without XRT and a card.
 *
 * Selector: xrt:<index>|<BDF>[,kernel=<name>][,flow=none|hs|chain]
 */
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include <experimental/xrt_ip.h>
#include <version.h>
#include <xrt/xrt_bo.h>
#include <xrt/xrt_device.h>

#include "u50_internal.h"

namespace {

struct XrtCtx {
    xrt::device dev;
    xrt::uuid uuid;
    std::unique_ptr<xrt::ip> ip;
    std::vector<std::unique_ptr<xrt::bo>> bos;
    uint64_t window_base = 0;
    int window_known = 0;
    std::string kernel = "cacheflex_top";
    uint32_t reg_base = CF_HOST_REG_BASE_FLOW_A_AP_CTRL_NONE;
};

int map_gpa(XrtCtx *x, uint64_t gpa, size_t n, xrt::bo **bo, uint64_t *off) {
    if (gpa < CF_MM_DRAM_BASE || gpa - CF_MM_DRAM_BASE + n > CF_MM_DRAM_SIZE_U50_BOARD) return U50_E_RANGE;
    uint64_t rel = gpa - CF_MM_DRAM_BASE;
    size_t pc = (size_t)(rel / U50_HBM_PC_BYTES);
    if ((rel + n - 1) / U50_HBM_PC_BYTES != pc) return U50_E_RANGE; /* caller splits at PC boundaries */
    try {
        if (!x->bos[pc]) {
            /*
             * device_only performs direct PCIe XDMA pread/pwrite into HBM without a
             * 256 MiB host-RAM shadow buffer, avoiding XRT 2.17 partial-offset sync
             * staleness on sub-page host/guest mailbox handoffs.
             */
            x->bos[pc].reset(new xrt::bo(x->dev, (size_t)U50_HBM_PC_BYTES, xrt::bo::flags::device_only, (unsigned)pc));
            uint64_t addr = x->bos[pc]->address();
            if (pc == 0 && !x->window_known) x->window_base = addr, x->window_known = 1;
            if (!x->window_known || addr != x->window_base + pc * U50_HBM_PC_BYTES) return U50_E_RANGE;
        }
    } catch (...) {
        return U50_E_AXI;
    }
    *bo = x->bos[pc].get();
    *off = rel % U50_HBM_PC_BYTES;
    return U50_OK;
}

int x_reg_read(void *ctx, uint32_t off, uint32_t *v) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    if (!x->ip) return U50_E_STATE;
    try {
        *v = x->ip->read_register(off);
    } catch (...) {
        return U50_E_AXI;
    }
    return U50_OK;
}

int x_reg_write(void *ctx, uint32_t off, uint32_t v) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    if (!x->ip) return U50_E_STATE;
    try {
        x->ip->write_register(off, v);
    } catch (...) {
        return U50_E_AXI;
    }
    return U50_OK;
}

int x_hbm_xfer(void *ctx, uint64_t gpa, void *buf, size_t n, int to_dev) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    uint8_t *p = static_cast<uint8_t *>(buf);
    while (n) {
        uint64_t rel = gpa - CF_MM_DRAM_BASE;
        size_t take = (size_t)(U50_HBM_PC_BYTES - rel % U50_HBM_PC_BYTES);
        if (take > n) take = n;
        xrt::bo *bo;
        uint64_t off;
        int rc = map_gpa(x, gpa, take, &bo, &off);
        if (rc) return rc;
        try {
            if (to_dev) {
                bo->write(p, take, off);
            } else {
                bo->read(p, take, off);
            }
        } catch (...) {
            return U50_E_AXI;
        }
        gpa += take, p += take, n -= take;
    }
    return U50_OK;
}

int x_hbm_write(void *ctx, uint64_t gpa, const void *src, size_t n) {
    return x_hbm_xfer(ctx, gpa, const_cast<void *>(src), n, 1);
}
int x_hbm_read(void *ctx, uint64_t gpa, void *dst, size_t n) { return x_hbm_xfer(ctx, gpa, dst, n, 0); }

int x_wait_us(void *, uint32_t us) {
    u50_sleep_us(us);
    return U50_OK;
}

int x_program(void *ctx, const char *path, const char *, const char *) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    if (!strstr(path, ".xclbin")) return U50_E_UNSUPPORTED; /* Flow B .bit needs hw_server / JTAG */
    try {
        x->uuid = x->dev.load_xclbin(std::string(path)); /* volatile: dynamic region only */
        x->ip.reset(new xrt::ip(x->dev, x->uuid, x->kernel));
        x->bos.clear();
        x->bos.resize(U50_HBM_GUEST_PCS);
        x->window_known = 0;
    } catch (...) {
        return U50_E_WRONG_SHELL;
    }
    return U50_OK;
}

double json_num(const u50_json_t *j) {
    if (!j) return -1;
    if (j->type == U50_J_NUM) return j->num;
    if (j->type == U50_J_STR) return strtod(j->s, nullptr);
    return -1;
}

int x_telemetry(void *ctx, u50_telemetry_t *t) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    try {
        std::string th = x->dev.get_info<xrt::info::device::thermal>();
        std::string el = x->dev.get_info<xrt::info::device::electrical>();
        char err[128];
        u50_json_t *jt = u50_json_parse(th.data(), th.size(), err, sizeof(err));
        u50_json_t *je = u50_json_parse(el.data(), el.size(), err, sizeof(err));
        double temp = -1, hbm = -1;
        const u50_json_t *pw = u50_jget(je, "power_consumption_watts");
        if (!pw) pw = u50_jget(je, "power_consuming_watts");
        double power = json_num(pw);
        const char *pwarn = u50_jgetstr(je, "power_consumption_warning");
        u50_json_t *arr = u50_jget(jt, "thermals");
        for (size_t i = 0; arr && arr->type == U50_J_ARR && i < arr->n; i++) {
            const char *pres = u50_jgetstr(arr->items[i], "is_present");
            if (pres && strcmp(pres, "false") == 0) continue;
            const char *loc = u50_jgetstr(arr->items[i], "location_id");
            double v = json_num(u50_jget(arr->items[i], "temp_C"));
            if (loc && strstr(loc, "hbm")) {
                if (v > hbm) hbm = v; /* hottest HBM stack sensor */
            } else if (loc && strstr(loc, "fpga")) {
                if (v > temp) temp = v;
            }
        }
        u50_json_free(jt);
        u50_json_free(je);
        /* the 85 C abort limit covers the FPGA and HBM sensors: both must be readable */
        if (temp < 0 || hbm < 0 || power < 0) return U50_E_TELEMETRY;
        t->valid = 1;
        t->fpga_temp_c = temp;
        t->hbm_temp_c = hbm;
        t->board_power_w = power;
        t->throttling = (pwarn && strcmp(pwarn, "true") == 0) ? 1 : 0;
        t->airflow_ok = 1;
        u50_strlcpy(t->source, "xrt::info::device thermal/electrical", sizeof(t->source));
    } catch (...) {
        return U50_E_TELEMETRY;
    }
    return U50_OK;
}

int x_board_info(void *ctx, u50_board_info_t *bi) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    try {
        std::string name = x->dev.get_info<xrt::info::device::name>();
        u50_strlcpy(bi->shell, name.c_str(), sizeof(bi->shell));
        u50_strlcpy(bi->pcie_bdf, x->dev.get_info<xrt::info::device::bdf>().c_str(), sizeof(bi->pcie_bdf));
        if (name.find("u50lv") != std::string::npos) u50_strlcpy(bi->sku, "A-U50-P00G-LV-G", sizeof(bi->sku));
        else if (name.find("u50") != std::string::npos) u50_strlcpy(bi->sku, "A-U50-P00G-PQ-G", sizeof(bi->sku));
        else bi->sku[0] = 0;
    } catch (...) {
        return U50_E_DEVICE_LOST;
    }
    bi->serial[0] = 0;
    try {
        std::string pl = x->dev.get_info<xrt::info::device::platform>();
        char err[128];
        u50_json_t *jp = u50_json_parse(pl.data(), pl.size(), err, sizeof(err));
        u50_json_t *arr = u50_jget(jp, "platforms");
        if (arr && arr->type == U50_J_ARR && arr->n > 0) {
            const u50_json_t *ctrl = u50_jget(arr->items[0], "controller");
            const u50_json_t *cmc = u50_jget(ctrl, "card_mgmt_controller");
            const char *sn = u50_jgetstr(cmc, "serial_number");
            if (sn && *sn) u50_strlcpy(bi->serial, sn, sizeof(bi->serial));
        }
        u50_json_free(jp);
    } catch (...) {
    }
    u50_strlcpy(bi->xrt_version, xrt_build_version, sizeof(bi->xrt_version));
    const char *emu = getenv("XCL_EMULATION_MODE");
    u50_strlcpy(bi->environment, emu && strcmp(emu, "hw_emu") == 0 ? "fpga_hardware_emulation" : "u50_board",
                sizeof(bi->environment));
    return U50_OK;
}

int x_full_reset(void *ctx) {
    XrtCtx *x = static_cast<XrtCtx *>(ctx);
    if (!x->ip) return U50_OK;
    try {
        x->ip->write_register(x->reg_base + CF_HREG_CONTROL, CF_HREG_CONTROL_SOFT_RESET);
        for (int i = 0; i < 1000; i++) {
            uint32_t st = x->ip->read_register(x->reg_base + CF_HREG_STATUS);
            if (!(st & CF_HREG_STATUS_BUSY)) break;
            u50_sleep_us(1000);
        }
        x->ip->write_register(x->reg_base + CF_HREG_CONTROL, CF_HREG_CONTROL_CLEAR_DONE_ERROR);
        x->bos.clear();
        x->bos.resize(U50_HBM_GUEST_PCS);
        x->window_known = 0;
    } catch (...) {
        return U50_E_AXI;
    }
    return U50_OK;
}

void x_close(void *ctx) { delete static_cast<XrtCtx *>(ctx); }

const u50_backend_ops_t g_xrt_ops = {
    "xrt", x_reg_read, x_reg_write, x_hbm_write, x_hbm_read, x_wait_us,
    x_program, x_telemetry, x_board_info, x_full_reset, x_close,
};

} // namespace

extern "C" int u50_xrt_impl_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                                 char *err, size_t errlen) {
    std::string a = args ? args : "";
    std::string which = a.substr(0, a.find(','));
    char v[128];
    std::unique_ptr<XrtCtx> x(new XrtCtx);
    if (u50_kv_get(a.c_str(), "kernel", v, sizeof(v))) x->kernel = v;
    if (u50_kv_get(a.c_str(), "flow", v, sizeof(v)) && (!strcmp(v, "hs") || !strcmp(v, "chain")))
        x->reg_base = CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS;
    try {
        if (which.empty() || which.find(':') == std::string::npos)
            x->dev = xrt::device((unsigned)strtoul(which.empty() ? "0" : which.c_str(), nullptr, 10));
        else
            x->dev = xrt::device(which);
    } catch (const std::exception &e) {
        snprintf(err, errlen, "xrt::device(%s): %s", which.c_str(), e.what());
        return U50_E_NODEV;
    }
    try {
        auto cur = x->dev.get_xclbin_uuid();
        if (cur) {
            x->uuid = cur;
            x->ip.reset(new xrt::ip(x->dev, x->uuid, x->kernel));
        }
    } catch (...) {
        x->ip.reset();
    }
    x->bos.resize(U50_HBM_GUEST_PCS);
    cfg->host_reg_base = x->reg_base;
    cfg->dram_size = CF_MM_DRAM_SIZE_U50_BOARD;
    cfg->core_clock_hz = 50000000ull; /* 50 MHz U50 kernel clock; overridden by platform DATA_CLK if reported */
    try {
        std::string pl = x->dev.get_info<xrt::info::device::platform>();
        char perr[128];
        u50_json_t *jp = u50_json_parse(pl.data(), pl.size(), perr, sizeof(perr));
        u50_json_t *arr = u50_jget(jp, "platforms");
        if (arr && arr->type == U50_J_ARR && arr->n > 0) {
            u50_json_t *clks = u50_jget(arr->items[0], "clocks");
            for (size_t i = 0; clks && clks->type == U50_J_ARR && i < clks->n; i++) {
                const char *id = u50_jgetstr(clks->items[i], "id");
                double mhz = json_num(u50_jget(clks->items[i], "freq_mhz"));
                if (id && strcmp(id, "DATA_CLK") == 0 && mhz > 0 && mhz < 150.0)
                    cfg->core_clock_hz = (uint64_t)(mhz * 1e6);
            }
        }
        u50_json_free(jp);
    } catch (...) {
    }
    *ops = &g_xrt_ops;
    *ctx = x.release();
    return U50_OK;
}
