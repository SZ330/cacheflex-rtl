// The public host API must be consumable from C++ (HOST-001 "C/C++ library").
#include <cstdio>
#include <memory>

#include "u50_host.h"
#include "u50_mock_guest.h"

int main() {
    u50_device_t *raw = nullptr;
    char err[256];
    if (u50_open_ex("mock:vlen=256,mode=bl", &raw, err, sizeof(err)) != U50_OK) {
        std::fprintf(stderr, "open: %s\n", err);
        return 1;
    }
    std::unique_ptr<u50_device_t, int (*)(u50_device_t *)> dev(raw, u50_close);
    cf_device_caps_t caps{};
    if (u50_read_caps(dev.get(), &caps) != U50_OK || caps.vlen_bits != 256 || caps.vlenb != 32) return 2;
    cf_counter_snapshot_t snap{};
    if (u50_get_counters(dev.get(), &snap) != U50_OK || !snap.consistent) return 3;
    if (u50_run(dev.get(), 0, 10) != U50_E_NO_GUEST) return 4;
    std::printf("cxx ok: %s\n", caps.hardware_profile_id);
    return 0;
}
