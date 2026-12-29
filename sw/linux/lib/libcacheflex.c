/*
 * libcacheflex - CacheFlex runtime over the /dev/cacheflex UAPI (see include/cacheflex.h).
 *
 * Validation that needs no kernel round trip (NULL out-pointers, zero sizes, size_t
 * overflow) happens here; everything else - versions, handle generations, windows,
 * alignment, user pointers, privileges - is enforced by the driver, never trusted to
 * the library.  The device fd is per process: after fork() the child opens its own
 * description (the driver answers EPERM on an inherited one).
 * cf_spm_load_vector/store_vector need user-mode spm_ld/spm_st and a Linux-enabled RVV
 * context; a LINUX_SCALAR_ONLY kernel (or no CacheFlex) reports CF_ERR_NOTSUP for them.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include "cacheflex.h"

static int cf_fd = -1; /* lock-free so static and threaded programs need no libpthread */
static pid_t cf_fd_pid;  /* process that opened cf_fd */

static int neg_errno(void)
{
	int e = errno;

	if (e == ENOTTY || e == ENOTSUP)
		return CF_ERR_NOTSUP; /* driver does not implement the command / no hardware */
	return e > 0 ? -e : CF_ERR_IO;
}

int cf_dev_fd(void)
{
	int fd = __atomic_load_n(&cf_fd, __ATOMIC_ACQUIRE);
	pid_t self = getpid();
	int expected = -1;

	if (fd >= 0 && __atomic_load_n(&cf_fd_pid, __ATOMIC_ACQUIRE) == self)
		return fd;
	if (fd >= 0 && __atomic_compare_exchange_n(&cf_fd, &fd, -1, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
		close(fd); /* inherited across fork: the driver binds a description to its opener (EPERM) */
	fd = open(CF_UAPI_DEVICE, O_RDWR | O_CLOEXEC);
	if (fd < 0) {
		int e = errno;

		/* no driver / no device node: CacheFlex is not available (fail closed) */
		if (e == ENOENT || e == ENXIO || e == ENODEV)
			return CF_ERR_NOTSUP;
		return e == EACCES ? CF_ERR_PERM : -e;
	}
	__atomic_store_n(&cf_fd_pid, self, __ATOMIC_RELEASE);
	if (!__atomic_compare_exchange_n(&cf_fd, &expected, fd, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
		close(fd);
		fd = expected;
	}
	return fd;
}

void cf_dev_close(void)
{
	int fd = __atomic_exchange_n(&cf_fd, -1, __ATOMIC_ACQ_REL);

	if (fd >= 0)
		close(fd);
}

int cf_ioctl_raw(unsigned long cmd, void *arg)
{
	int fd = cf_dev_fd();

	if (fd < 0)
		return fd;
	return ioctl(fd, cmd, arg) == 0 ? CF_OK : neg_errno();
}

int cf_query_caps(cf_caps_t *caps)
{
	struct cf_caps c;
	int r;

	if (!caps)
		return CF_ERR_INVAL;
	memset(&c, 0, sizeof(c));
	c.abi_version = CF_UAPI_VERSION;
	r = cf_ioctl_raw(CF_IOC_QUERY_CAPS, &c);
	if (r == CF_OK)
		*caps = c;
	return r;
}

int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out)
{
	struct cf_ioc_alloc a;
	int r;

	if (!out)
		return CF_ERR_INVAL;
	*out = CF_SPM_HANDLE_INVALID;
	memset(&a, 0, sizeof(a));
	a.uapi_version = CF_UAPI_VERSION;
	a.flags = flags;
	a.bytes = bytes;
	r = cf_ioctl_raw(CF_IOC_ALLOC, &a);
	if (r == CF_OK)
		*out = a.handle;
	return r;
}

int cf_spm_release(cf_spm_handle_t handle, unsigned preserve)
{
	struct cf_ioc_handle h;

	memset(&h, 0, sizeof(h));
	h.uapi_version = CF_UAPI_VERSION;
	h.flags = preserve ? CF_IOC_RELEASE_PRESERVE : 0u;
	h.handle = handle;
	return cf_ioctl_raw(CF_IOC_RELEASE, &h);
}

static int cf_copy(unsigned long cmd, cf_spm_handle_t h, size_t spm_off, const void *user, size_t bytes)
{
	struct cf_ioc_copy c;

	if (bytes && (uintptr_t)user + bytes < (uintptr_t)user)
		return CF_ERR_FAULT;
	if (spm_off + bytes < spm_off)
		return CF_ERR_INVAL;
	memset(&c, 0, sizeof(c));
	c.uapi_version = CF_UAPI_VERSION;
	c.handle = h;
	c.spm_off = spm_off;
	c.user_addr = (uint64_t)(uintptr_t)user;
	c.bytes = bytes;
	return cf_ioctl_raw(cmd, &c);
}

int cf_spm_copy_in(cf_spm_handle_t h, size_t spm_off, const void *regular_src, size_t bytes)
{
	return cf_copy(CF_IOC_COPY_IN, h, spm_off, regular_src, bytes);
}

int cf_spm_copy_out(void *regular_dst, cf_spm_handle_t h, size_t spm_off, size_t bytes)
{
	return cf_copy(CF_IOC_COPY_OUT, h, spm_off, regular_dst, bytes);
}

int cf_spm_fence(cf_spm_handle_t h)
{
	struct cf_ioc_handle f;

	memset(&f, 0, sizeof(f));
	f.uapi_version = CF_UAPI_VERSION;
	f.handle = h;
	return cf_ioctl_raw(CF_IOC_FENCE, &f);
}

int cf_spm_status(cf_spm_handle_t h, struct cf_ioc_status *st)
{
	struct cf_ioc_status s;
	int r;

	if (!st)
		return CF_ERR_INVAL;
	memset(&s, 0, sizeof(s));
	s.uapi_version = CF_UAPI_VERSION;
	s.handle = h;
	r = cf_ioctl_raw(CF_IOC_STATUS, &s);
	if (r == CF_OK)
		*st = s;
	return r;
}

/* User-mode spm_ld/spm_st need CF hardware and a Linux RVV context (CF_CAP_SPM and
 * CF_CAP_RVV); this library is built for the LINUX_SCALAR_ONLY kernel and never emits
 * CacheFlex or RVV instructions itself, so it reports the feature as unsupported. */
int cf_spm_load_vector(cf_spm_handle_t h, size_t spm_off, void *vector_result, size_t active_bytes)
{
	cf_caps_t c;
	int r = cf_query_caps(&c);

	(void)h; (void)spm_off; (void)vector_result; (void)active_bytes;
	if (r != CF_OK)
		return r;
	return CF_ERR_NOTSUP;
}

int cf_spm_store_vector(cf_spm_handle_t h, size_t spm_off, const void *vector_src, size_t active_bytes)
{
	cf_caps_t c;
	int r = cf_query_caps(&c);

	(void)h; (void)spm_off; (void)vector_src; (void)active_bytes;
	if (r != CF_OK)
		return r;
	return CF_ERR_NOTSUP;
}

const char *cf_strerror(int err)
{
	switch (err) {
	case CF_OK: return "CF_OK";
	case CF_ERR_PERM: return "CF_ERR_PERM";
	case CF_ERR_IO: return "CF_ERR_IO";
	case CF_ERR_BADHANDLE: return "CF_ERR_BADHANDLE";
	case CF_ERR_NOMEM: return "CF_ERR_NOMEM";
	case CF_ERR_FAULT: return "CF_ERR_FAULT";
	case CF_ERR_BUSY: return "CF_ERR_BUSY";
	case CF_ERR_INVAL: return "CF_ERR_INVAL";
	case CF_ERR_NOSPC: return "CF_ERR_NOSPC";
	case CF_ERR_PROTO: return "CF_ERR_PROTO";
	case CF_ERR_NOTSUP: return "CF_ERR_NOTSUP";
	case CF_ERR_TIMEDOUT: return "CF_ERR_TIMEDOUT";
	default: return "CF_ERR_?";
	}
}
