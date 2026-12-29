/*
 * Linux side of the runtime interface that the FP16 GEMM / attention kernels of sw/kernels use, so that
 * a guest process runs the same kernel objects as the bare-metal images (COMPILER_SW_SPEC.md SW-014..016).
 *
 * The kernels call cf_spm_alloc / cf_spm_window / cf_spm_release and a bump heap.  libcacheflex already
 * provides the first and the last over /dev/cacheflex, but drops the window that CF_IOC_ALLOC returns.  The
 * link step wraps those two calls (--wrap) so that the window of each live handle is remembered here; user mode
 * then issues spm_ld / spm_st / spm_cp / spm_wb itself (ISA_ABI_SPEC.md section 1: user instructions), and
 * all way management stays in the driver.
 */
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>

#include "cacheflex.h"
#include "perf_counters.h"
#include "rvv_guest.h"

/* SPM instructions issued by the kernels (CF_SPM_COUNT); a baseline program has none to count */
cf_spm_sw_counters_t cf_spm_sw_counters;

#if CF_VARIANT_CF
#define MAX_HANDLES 8

static struct {
	cf_spm_handle_t h;
	uint64_t base, bytes;
} win[MAX_HANDLES];

int __real_cf_spm_release(cf_spm_handle_t handle, unsigned preserve);

int __wrap_cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out)
{
	struct cf_ioc_alloc a;
	int i, r;

	if (!out || bytes == 0)
		return CF_ERR_INVAL;
	*out = CF_SPM_HANDLE_INVALID;
	for (i = 0; i < MAX_HANDLES && win[i].h; i++)
		;
	if (i == MAX_HANDLES)
		return CF_ERR_NOSPC;
	memset(&a, 0, sizeof(a));
	a.uapi_version = CF_UAPI_VERSION;
	a.flags = flags;
	a.bytes = bytes;
	r = cf_ioctl_raw(CF_IOC_ALLOC, &a);
	if (r != CF_OK)
		return r;
	win[i].h = a.handle;
	win[i].base = a.spm_base;
	win[i].bytes = a.spm_bound - a.spm_base;
	*out = a.handle;
	return CF_OK;
}

int __wrap_cf_spm_release(cf_spm_handle_t handle, unsigned preserve)
{
	int i;

	for (i = 0; i < MAX_HANDLES; i++)
		if (handle && win[i].h == handle)
			win[i].h = 0;
	return __real_cf_spm_release(handle, preserve);
}

/* absolute SPM window [*abs_off, *abs_off + *bytes) of a live handle of this process */
int cf_spm_window(cf_spm_handle_t h, uint64_t *abs_off, uint64_t *bytes)
{
	int i;

	for (i = 0; i < MAX_HANDLES; i++)
		if (h && win[i].h == h) {
			*abs_off = win[i].base;
			*bytes = win[i].bytes;
			return CF_OK;
		}
	return CF_ERR_INVAL;
}
#endif /* CF_VARIANT_CF */

/*
 * bump heap: one anonymous mapping, populated by demand faults (vector stores take some of them).  The largest user is
 * the W1 pair, 86 MiB of B, 1 MiB of A and four 2.7 MiB outputs; the guest has 208 MiB.
 */
#define HEAP_BYTES (128ul << 20)
static char *heap;
static size_t heap_used;

void *cf_heap_alloc(size_t bytes, size_t align)
{
	size_t at;

	if (!heap) {
		heap = mmap(NULL, HEAP_BYTES, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
		if (heap == MAP_FAILED) {
			heap = NULL;
			return NULL;
		}
	}
	if (align < 64)
		align = 64;
	at = (heap_used + align - 1) & ~(align - 1);
	if (at > HEAP_BYTES || bytes > HEAP_BYTES - at)
		return NULL;
	heap_used = at + bytes;
	return heap + at;
}

size_t cf_heap_mark(void) { return heap_used; }
void cf_heap_release(size_t mark) { heap_used = mark; }
size_t cf_heap_free_bytes(void) { return HEAP_BYTES - heap_used; }
