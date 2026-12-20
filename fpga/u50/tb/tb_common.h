// tb_common.h - shared Verilator C++ testbench helpers for the U50 shell unit suites.
//
// Every suite binary accepts:  --list            print the test names
//                              <name>|all        run one test (or all), printing "PASS <name>" or
//                                                "FAIL <name>: <reason>" and exiting non-zero on failure.
// Each test builds a fresh model.  A cycle is: agents drive inputs, clk=0 + eval (combinational outputs
// settle), agents sample handshakes (VALID && READY), clk=1 + eval (registers update).
#pragma once

#include <verilated.h>

#include <array>
#include <cinttypes>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <map>
#include <memory>
#include <random>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <unordered_map>
#include <vector>

namespace tb {

struct TestFailure : std::runtime_error {
    explicit TestFailure(const std::string &m) : std::runtime_error(m) {}
};

inline std::string fmt(const char *f, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, f);
    vsnprintf(buf, sizeof(buf), f, ap);
    va_end(ap);
    return buf;
}

#define TB_CHECK(cond, ...)                                                                              \
    do {                                                                                                 \
        if (!(cond))                                                                                     \
            throw ::tb::TestFailure(::tb::fmt("%s:%d: %s: ", __FILE__, __LINE__, #cond) + ::tb::fmt(__VA_ARGS__)); \
    } while (0)
#define TB_EQ(a, b, what)                                                                                \
    do {                                                                                                 \
        uint64_t _a = (uint64_t)(a), _b = (uint64_t)(b);                                                 \
        if (_a != _b)                                                                                    \
            throw ::tb::TestFailure(::tb::fmt("%s:%d: %s: got 0x%" PRIx64 " expected 0x%" PRIx64,        \
                                              __FILE__, __LINE__, what, _a, _b));                        \
    } while (0)

using TestFn = std::function<void()>;
inline std::vector<std::pair<std::string, TestFn>> &registry() {
    static std::vector<std::pair<std::string, TestFn>> r;
    return r;
}
struct Reg {
    Reg(const char *n, TestFn f) { registry().emplace_back(n, std::move(f)); }
};
#define TB_TEST(name)                                                                                    \
    static void test_##name();                                                                           \
    static ::tb::Reg reg_##name(#name, test_##name);                                                     \
    static void test_##name()

inline int run_main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s --list | all | <test>\n", argv[0]);
        return 2;
    }
    std::string what = argv[1];
    if (what == "--list") {
        for (auto &t : registry()) printf("%s\n", t.first.c_str());
        return 0;
    }
    int fails = 0, ran = 0;
    for (auto &t : registry()) {
        if (what != "all" && what != t.first) continue;
        ran++;
        try {
            t.second();
            printf("PASS %s\n", t.first.c_str());
        } catch (const std::exception &e) {
            printf("FAIL %s: %s\n", t.first.c_str(), e.what());
            fails++;
        }
        fflush(stdout);
    }
    if (!ran) {
        printf("FAIL %s: no such test\n", what.c_str());
        return 2;
    }
    return fails ? 1 : 0;
}

// ------------------------------------------------------------------ wide-signal helpers
template <std::size_t N> inline uint8_t wbyte(const VlWide<N> &w, unsigned i) { return (w[i / 4] >> (8 * (i % 4))) & 0xFF; }
template <std::size_t N> inline void wset(VlWide<N> &w, unsigned i, uint8_t v) {
    w[i / 4] = (w[i / 4] & ~(0xFFu << (8 * (i % 4)))) | ((uint32_t)v << (8 * (i % 4)));
}
template <typename T> inline bool sbit(T s, unsigned i) { return (s >> i) & 1; }
template <std::size_t N> inline bool sbit(const VlWide<N> &s, unsigned i) { return (s[i / 32] >> (i % 32)) & 1; }
template <typename T> inline void sset(T &s, unsigned i, bool v) {
    s = v ? (T)(s | ((T)1 << i)) : (T)(s & ~((T)1 << i));
}

inline uint32_t crc32(const uint8_t *p, size_t n) {
    uint32_t c = 0xFFFFFFFFu;
    while (n--) {
        c ^= *p++;
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u)));
    }
    return ~c;
}

// ------------------------------------------------------------------ sparse byte memory
struct Memory {
    std::unordered_map<uint64_t, std::array<uint8_t, 4096>> pages;
    uint8_t rd(uint64_t a) const {
        auto it = pages.find(a >> 12);
        return it == pages.end() ? 0 : it->second[a & 0xFFF];
    }
    void wr(uint64_t a, uint8_t v) {
        auto it = pages.find(a >> 12);
        if (it == pages.end()) it = pages.emplace(a >> 12, std::array<uint8_t, 4096>{}).first;
        it->second[a & 0xFFF] = v;
    }
    void write(uint64_t a, const void *src, size_t n) {
        const uint8_t *s = (const uint8_t *)src;
        for (size_t i = 0; i < n; i++) wr(a + i, s[i]);
    }
    void read(uint64_t a, void *dst, size_t n) const {
        uint8_t *d = (uint8_t *)dst;
        for (size_t i = 0; i < n; i++) d[i] = rd(a + i);
    }
    uint32_t rd32(uint64_t a) const { uint32_t v; read(a, &v, 4); return v; }
    uint64_t rd64(uint64_t a) const { uint64_t v; read(a, &v, 8); return v; }
};

inline void put32(std::vector<uint8_t> &b, size_t off, uint32_t v) { memcpy(&b[off], &v, 4); }
inline void put16(std::vector<uint8_t> &b, size_t off, uint16_t v) { memcpy(&b[off], &v, 2); }
inline void put64(std::vector<uint8_t> &b, size_t off, uint64_t v) { memcpy(&b[off], &v, 8); }

}  // namespace tb
