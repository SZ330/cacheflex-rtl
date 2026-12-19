/*
 * u50_xrt.c - XRT / PCIe backend entry point.
 *
 * Built without U50_WITH_XRT (the default on hosts without the XRT SDK), "xrt:..." selectors probe
 * sysfs for Xilinx PCIe functions (vendor 0x10ee) for the error message and fail closed with
 * U50_E_BLOCKED: no register or HBM access is attempted and no PASS can be produced.  With
 * U50_WITH_XRT=1 the XRT native API implementation in u50_xrt_impl.cpp is linked in.
 */
#include <dirent.h>
#include <string.h>

#include "u50_internal.h"

static size_t probe_xilinx_pcie(char *list, size_t len) {
    DIR *d = opendir("/sys/bus/pci/devices");
    size_t n = 0;
    struct dirent *e;
    if (list && len) list[0] = 0;
    if (!d) return 0;
    while ((e = readdir(d)) != NULL) {
        char path[512], v[16] = {0};
        if (e->d_name[0] == '.') continue;
        snprintf(path, sizeof(path), "/sys/bus/pci/devices/%s/vendor", e->d_name);
        FILE *f = fopen(path, "r");
        if (!f) continue;
        if (fgets(v, sizeof(v), f) && strncmp(v, "0x10ee", 6) == 0) {
            if (list && strlen(list) + strlen(e->d_name) + 2 < len) {
                if (n) strcat(list, " ");
                strcat(list, e->d_name);
            }
            n++;
        }
        fclose(f);
    }
    closedir(d);
    return n;
}

#ifdef U50_WITH_XRT
int u50_xrt_impl_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                      char *err, size_t errlen);
#endif

int u50_xrt_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                 char *err, size_t errlen) {
    char devs[256];
    size_t n = probe_xilinx_pcie(devs, sizeof(devs));
#ifdef U50_WITH_XRT
    if (n == 0) {
        snprintf(err, errlen, "no Xilinx PCIe function (vendor 0x10ee) present; physical Alveo U50 required");
        return U50_E_BLOCKED;
    }
    return u50_xrt_impl_open(args, ctx, ops, cfg, err, errlen);
#else
    (void)args, (void)ctx, (void)ops, (void)cfg;
    if (n)
        snprintf(err, errlen, "host library built without XRT (U50_WITH_XRT=1 with XILINX_XRT set is required); "
                              "Xilinx PCIe functions present: %s", devs);
    else
        snprintf(err, errlen, "host library built without XRT and no Xilinx PCIe function (vendor 0x10ee) present; "
                              "physical Alveo U50 with XRT required");
    return U50_E_BLOCKED;
#endif
}
