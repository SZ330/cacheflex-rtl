// SPDX-License-Identifier: GPL-2.0
/*
 * /dev/cacheflex - CacheFlex SPM kernel driver (OS_LINUX_SPEC.md LNX-015..022,
 * OSK-004..011; frozen UAPI contracts/generated/cacheflex_uapi.h, ABI-LNX-01..04).
 *
 * Every request is checked in the order of ABI-LNX-04, before any hardware operation
 * (steps 1 to 5 up to the payload copy are cfc_check_request() in cf_core.c):
 *   1 the caller is the process that opened the fd (EPERM; a forked child on an
 *     inherited fd), before any user memory is read
 *   2 version word readable (EFAULT) and compatible (EPROTO)
 *   3 backend present (EOPNOTSUPP for everything but QUERY_CAPS)
 *   4 operation privilege: the seven commands need no capability beyond opening and owning the
 *     fd (the device is mode 0666), so this step is for future privileged commands.  The SPM
 *     management instructions are executed by this driver only and trap in user mode
 *   5 rest of the request readable (EFAULT) -> flags / reserved words (EINVAL) -> handle
 *     generation (EBADF) -> window and 64 B alignment (EINVAL) -> user VA pinned in full
 *     (EFAULT, zero destination bytes written) -> quota / ways (ENOSPC)
 *
 * Backends:
 *   hw      - CacheFlex hardware (cacheflex_hw_key on): spm_allocate/spm_deallocate
 *             and kernel-mode spm_cp/spm_wb on the pinned pages, every instruction
 *             under an exception-table fixup (a fault is an error code, never an oops);
 *   none    - no CacheFlex (normal-L2 or linux_cf_disabled): fail closed;
 *   swmodel - DIAGNOSTIC ONLY (module parameter swmodel=1): the same policy core and
 *             user-memory paths over a kernel-memory SPM model, so the UAPI checks can
 *             be exercised on a normal-L2 kernel.  QUERY_CAPS never reports CF_CAP_SPM
 *             for it and its results are never CacheFlex qualification evidence.
 * Handles belong to the opening process and file description; they are discarded on
 * exec (cacheflex exec notifier) and on final close.  Observability: dmesg and
 * /sys/class/misc/cacheflex/{features,ways,counters} (no SPM data).
 */
#define pr_fmt(fmt) "cacheflex: " fmt

#include <linux/device.h>
#include <linux/fs.h>
#include <linux/highmem.h>
#include <linux/list.h>
#include <linux/miscdevice.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/notifier.h>
#include <linux/pid.h>
#include <linux/sched.h>
#include <linux/slab.h>
#include <linux/uaccess.h>
#include <linux/vmalloc.h>
#include <asm/asm-extable.h>
#include <asm/cacheflex_core.h>
#include <asm/csr.h>

#include "cacheflex_uapi.h"
#include "cf_core.h"

static bool swmodel;
module_param(swmodel, bool, 0444);
MODULE_PARM_DESC(swmodel, "DIAGNOSTIC: kernel-memory SPM model when CacheFlex hardware is absent (never qualification evidence)");
static unsigned int quota_ways = 4;
module_param(quota_ways, uint, 0444);
MODULE_PARM_DESC(quota_ways, "SPM ways one process may hold (capped at the convertible ways)");

#define CF_FENCE_SPINS	1000000

enum { CF_BACKEND_NONE, CF_BACKEND_HW, CF_BACKEND_SWMODEL };
static const char *const cf_backend_name[] = { "none", "hw", "swmodel" };

struct cf_backing {
	struct list_head node;
	void *buf;
	size_t bytes;
};

struct cf_file {
	struct list_head node;
	struct pid *tgid;		/* opening process; key of quota and window accounting */
	u16 owner_id;			/* spm_ctl.OWNER_ID of this description */
	struct list_head backings;	/* preserve spills (kept until final close) */
	u64 bridges, spills;
};

static struct {
	struct mutex lock;
	int backend;
	struct cfc_state core;
	struct list_head files;
	u8 *swmem;			/* swmodel: whole SPM namespace */
	u16 next_owner;
	u64 alloc, release, release_preserve, bridges, spills, exec_release, close_release;
	u64 eproto, eperm, enotsup, einval, ebadf, efault, enospc, eio;
} cf;

/* ---------------------------------------------------------------- hardware */
static int cf_hw_way_op(bool alloc, unsigned long operand, unsigned long *rd)
{
	unsigned long out = 0;
	int err = 0;

	if (alloc)
		asm volatile("1:	.insn r 0x2b, 1, 0, %[out], %[op], x0\n"	/* spm_allocate */
			     "2:\n"
			     _ASM_EXTABLE_UACCESS_ERR_ZERO(1b, 2b, %[err], %[out])
			     : [out] "+r" (out), [err] "+r" (err) : [op] "r" (operand) : "memory");
	else
		asm volatile("1:	.insn r 0x2b, 2, 0, %[out], %[op], x0\n"	/* spm_deallocate */
			     "2:\n"
			     _ASM_EXTABLE_UACCESS_ERR_ZERO(1b, 2b, %[err], %[out])
			     : [out] "+r" (out), [err] "+r" (err) : [op] "r" (operand) : "memory");
	*rd = out;
	return err;
}

static int cf_hw_bridge(bool to_spm, void *va, u64 spm_off)
{
	unsigned long dummy = 0;
	int err = 0;

	if (to_spm)
		asm volatile("1:	.insn r 0x0b, 2, 0, x0, %[va], %[off]\n"	/* spm_cp */
			     "2:\n"
			     _ASM_EXTABLE_UACCESS_ERR_ZERO(1b, 2b, %[err], %[d])
			     : [err] "+r" (err), [d] "+r" (dummy) : [va] "r" (va), [off] "r" (spm_off) : "memory");
	else
		asm volatile("1:	.insn r 0x0b, 3, 0, x0, %[off], %[va]\n"	/* spm_wb */
			     "2:\n"
			     _ASM_EXTABLE_UACCESS_ERR_ZERO(1b, 2b, %[err], %[d])
			     : [err] "+r" (err), [d] "+r" (dummy) : [va] "r" (va), [off] "r" (spm_off) : "memory");
	return err;
}

/* program the calling thread's descriptor and CSRs with its process's SPM window */
static void cf_hw_bind_thread(struct cf_file *f)
{
	struct cacheflex_thread *t = &current->thread.cf;
	u64 lo, hi;
	u32 mask;

	cfc_tgid_span(&cf.core, (u64)(uintptr_t)f->tgid, &lo, &hi);
	cfc_count(&cf.core, 0, (u64)(uintptr_t)f->tgid, &mask);
	t->way_mask = mask;
	t->base = lo;
	t->bound = hi;
	t->abi_version = CF_UAPI_VERSION;
	t->owner_gen = f->owner_id;
	t->ctl = mask ? CF_SPM_CTL_ENABLE | ((u64)f->owner_id << CF_SPM_CTL_OWNER_SHIFT) : 0;
	if (mask)
		t->flags |= CF_THREAD_ACTIVE;
	else
		t->flags &= ~CF_THREAD_ACTIVE;
	csr_write(CF_CSR_SPM_BASE, t->base);
	csr_write(CF_CSR_SPM_BOUND, t->bound);
	csr_write(CF_CSR_SPM_CTL, t->ctl);
	atomic64_inc(&cacheflex_cnt.spm_ops);
}

static int cf_hw_fence(void)
{
	int spins = 0;
	u64 st;

	mb();
	do {
		st = csr_read(CF_CSR_SPM_STATUS);
	} while (CF_SPM_STATUS_PENDING(st) && ++spins < CF_FENCE_SPINS);
	return CF_SPM_STATUS_PENDING(st) ? -ETIMEDOUT : 0;
}

/* ---------------------------------------------------------------- backends */
static int cf_backend_alloc(struct cf_file *f, struct cfc_handle *h)
{
	unsigned long rd;
	u64 base = cfc_handle_base(&cf.core, h);

	if (cf.backend == CF_BACKEND_SWMODEL) {
		memset(cf.swmem + base, 0, (size_t)h->nways * cf.core.g.way_bytes);
		return 0;
	}
	if (cf_hw_way_op(true, cfc_handle_way_mask(h), &rd))
		return -EBUSY;	/* CAPACITY_BUSY / ILLEGAL_BITMAP_SELECTOR, zero state change */
	atomic64_inc(&cacheflex_cnt.spm_ops);
	cf_hw_bind_thread(f);
	return 0;
}

/* drain, then spill (preserve) or wipe; the ways are free for reuse afterwards */
static int cf_backend_release(struct cf_file *f, struct cfc_handle *h, bool preserve)
{
	size_t bytes = (size_t)h->nways * cf.core.g.way_bytes;
	u64 base = cfc_handle_base(&cf.core, h);
	struct cf_backing *b = NULL;
	unsigned long rd;
	int err = 0;

	if (preserve) {
		b = kzalloc(sizeof(*b), GFP_KERNEL);
		if (b)
			b->buf = alloc_pages_exact(bytes, GFP_KERNEL | __GFP_ZERO);	/* OSK-012 zero fill */
		if (!b || !b->buf) {
			kfree(b);
			b = NULL;
			preserve = false;	/* no backing: discard, reported below */
			err = -ENOMEM;
		}
	}
	if (cf.backend == CF_BACKEND_SWMODEL) {
		if (b)
			memcpy(b->buf, cf.swmem + base, bytes);
		memset(cf.swmem + base, 0, bytes);
	} else {
		if (b)
			csr_write(CF_CSR_SPM_BACKING_PTR, virt_to_phys(b->buf));
		if (cf_hw_way_op(false, cfc_handle_way_mask(h) | (preserve ? CF_SPM_DEALLOC_PRESERVE : 0), &rd))
			err = -EIO;
		atomic64_inc(&cacheflex_cnt.spm_ops);
		if (b)	/* the kernel counters count hardware SPM work only (LNX-T15) */
			atomic64_inc(&cacheflex_cnt.spill);
	}
	if (b) {
		b->bytes = bytes;
		list_add(&b->node, &f->backings);
		f->spills++;
		cf.spills++;
	}
	return err;
}

/* pin the whole user range first: a bad page fails before any byte moves */
static int cf_pin(u64 uaddr, u64 bytes, bool write, struct page ***pages_out, unsigned long *n_out)
{
	unsigned long first = uaddr >> PAGE_SHIFT, last = (uaddr + bytes - 1) >> PAGE_SHIFT;
	unsigned long n = last - first + 1;
	struct page **pages;
	long got;

	pages = kvmalloc_array(n, sizeof(*pages), GFP_KERNEL);
	if (!pages)
		return -ENOMEM;
	got = pin_user_pages_fast(uaddr & PAGE_MASK, n, write ? FOLL_WRITE : 0, pages);
	if (got != (long)n) {
		if (got > 0)
			unpin_user_pages(pages, got);
		kvfree(pages);
		return -EFAULT;
	}
	*pages_out = pages;
	*n_out = n;
	return 0;
}

static int cf_copy(struct cf_file *f, struct cfc_handle *h, bool to_spm, u64 spm_off, u64 uaddr, u64 bytes)
{
	u64 abs = cfc_handle_base(&cf.core, h) + spm_off, done = 0;
	struct page **pages;
	unsigned long n;
	int err;

	err = cf_pin(uaddr, bytes, !to_spm, &pages, &n);
	if (err)
		return err;
	if (cf.backend == CF_BACKEND_HW)
		cf_hw_bind_thread(f);
	while (done < bytes && !err) {
		u64 va = uaddr + done;
		unsigned long pg = (va >> PAGE_SHIFT) - (uaddr >> PAGE_SHIFT), off = va & ~PAGE_MASK;
		u64 chunk = min_t(u64, bytes - done, PAGE_SIZE - off);
		u8 *k = kmap_local_page(pages[pg]);

		if (cf.backend == CF_BACKEND_SWMODEL) {
			if (to_spm)
				memcpy(cf.swmem + abs + done, k + off, chunk);
			else
				memcpy(k + off, cf.swmem + abs + done, chunk);
		} else {
			u64 l;

			for (l = 0; l < chunk && !err; l += CFC_SLOT_BYTES)
				if (cf_hw_bridge(to_spm, k + off + l, abs + done + l))
					err = -EIO;
			atomic64_add(chunk / CFC_SLOT_BYTES, &cacheflex_cnt.spm_ops);
		}
		kunmap_local(k);
		done += chunk;
	}
	if (!err && cf.backend == CF_BACKEND_HW)
		err = cf_hw_fence();
	if (to_spm)
		unpin_user_pages(pages, n);
	else
		unpin_user_pages_dirty_lock(pages, n, true);
	kvfree(pages);
	if (!err) {
		h->bridges += bytes / CFC_SLOT_BYTES;
		f->bridges += bytes / CFC_SLOT_BYTES;
		cf.bridges += bytes / CFC_SLOT_BYTES;
	}
	return err;
}

static unsigned int cf_release_file_handles(struct cf_file *f)
{
	unsigned int i, n = 0;

	for (i = 0; i < CFC_MAX_HANDLES; i++) {
		struct cfc_handle *h = &cf.core.h[i];

		if (!h->gen || h->owner != (u64)(uintptr_t)f)
			continue;
		cf_backend_release(f, h, false);
		cfc_release(&cf.core, h);
		cf.release++;
		n++;
	}
	if (n && cf.backend == CF_BACKEND_HW && task_tgid(current) == f->tgid)
		cf_hw_bind_thread(f);
	return n;
}

/* ---------------------------------------------------------------- ioctls */
static u32 cf_caps_flags(void)
{
	u32 fl = CF_CAP_LINUX_UAPI;

	if (cf.backend == CF_BACKEND_HW)
		fl |= CF_CAP_SPM;
	if (cacheflex_rvv_enabled())
		fl |= CF_CAP_RVV;
	return fl;
}

static void cf_fill_caps(struct cf_caps *c)
{
	u32 vlen = cacheflex_hw_vlenb() * 8, used;

	memset(c, 0, sizeof(*c));
	c->abi_version = CF_UAPI_VERSION;
	c->spm_isa_version = cf.backend == CF_BACKEND_HW ? cacheflex_hw.isa_version : 0;
	/* hardware_profiles.code_rule: (mode << 8) | log2(vlen_bits), BL = 1, CF = 2 */
	c->hardware_profile_id = vlen ? ((cf.backend == CF_BACKEND_HW ? 2u : 1u) << 8) | ilog2(vlen) : 0;
	c->vlen_bits = vlen;
	c->max_l2_ways = cf.core.g.l2_ways;
	used = cf.core.used_way_mask;
	c->active_spm_ways = cf.backend == CF_BACKEND_HW ? hweight32(used) : 0;
	c->spm_slot_bytes = cf.backend == CF_BACKEND_HW ? CFC_SLOT_BYTES : 0;
	c->flags = cf_caps_flags();
}

static void cf_count_err(long err)
{
	switch (err) {
	case -EPROTO: cf.eproto++; break;
	case -EPERM: cf.eperm++; break;
	case -EOPNOTSUPP: cf.enotsup++; break;
	case -EINVAL: cf.einval++; break;
	case -EBADF: cf.ebadf++; break;
	case -EFAULT: cf.efault++; break;
	case -ENOSPC: cf.enospc++; break;
	case -EIO: cf.eio++; break;
	}
}

/* a request cfc_check_request() admitted; QUERY_CAPS is the only one that gets here without a backend */
static long cf_do_ioctl(struct cf_file *f, unsigned int cmd, void *buf)
{
	u64 owner = (u64)(uintptr_t)f;
	struct cfc_handle *h;
	int err;

	switch (cmd) {
	case CF_IOC_QUERY_CAPS:
		cf_fill_caps(buf);
		return 0;
	case CF_IOC_ALLOC: {
		struct cf_ioc_alloc *a = buf;

		if (cfc_reserved_zero(a->reserved, ARRAY_SIZE(a->reserved)))
			return -EINVAL;
		err = cfc_alloc(&cf.core, owner, (u64)(uintptr_t)f->tgid, a->flags, a->bytes, &h);
		if (err)
			return err;
		err = cf_backend_alloc(f, h);
		if (err) {
			cfc_release(&cf.core, h);
			return err;
		}
		a->handle = cfc_handle_value(&cf.core, h);
		a->spm_base = cfc_handle_base(&cf.core, h);
		a->spm_bound = a->spm_base + h->win;
		cf.alloc++;
		return 0;
	}
	case CF_IOC_COPY_IN:
	case CF_IOC_COPY_OUT: {
		struct cf_ioc_copy *c = buf;

		if (c->flags || cfc_reserved_zero(c->reserved, ARRAY_SIZE(c->reserved)))
			return -EINVAL;
		h = cfc_lookup(&cf.core, owner, c->handle, &err);
		if (!h)
			return err;
		err = cfc_check_copy(h, c->spm_off, c->user_addr, c->bytes);
		if (err)
			return err;
		return cf_copy(f, h, cmd == CF_IOC_COPY_IN, c->spm_off, c->user_addr, c->bytes);
	}
	case CF_IOC_FENCE:
	case CF_IOC_RELEASE: {
		struct cf_ioc_handle *r = buf;
		u32 allowed = cmd == CF_IOC_RELEASE ? CF_IOC_RELEASE_PRESERVE : 0;

		if ((r->flags & ~allowed) || cfc_reserved_zero(r->reserved, ARRAY_SIZE(r->reserved)))
			return -EINVAL;
		h = cfc_lookup(&cf.core, owner, r->handle, &err);
		if (!h)
			return err;
		if (cmd == CF_IOC_FENCE) {
			if (cf.backend == CF_BACKEND_HW)
				return cf_hw_fence();
			smp_mb();
			return 0;
		}
		err = cf_backend_release(f, h, r->flags & CF_IOC_RELEASE_PRESERVE);
		cfc_release(&cf.core, h);
		cf.release++;
		if (r->flags & CF_IOC_RELEASE_PRESERVE)
			cf.release_preserve++;
		if (cf.backend == CF_BACKEND_HW)
			cf_hw_bind_thread(f);
		return err;
	}
	case CF_IOC_STATUS: {
		struct cf_ioc_status *s = buf;
		u32 mask;

		if (s->flags || cfc_reserved_zero(s->reserved, ARRAY_SIZE(s->reserved)))
			return -EINVAL;
		if (s->handle) {
			h = cfc_lookup(&cf.core, owner, s->handle, &err);
			if (!h)
				return err;
			s->active_ways = cfc_handle_way_mask(h);
			s->alloc_count = 1;
			s->bridge_count = h->bridges;
		} else {
			s->alloc_count = cfc_count(&cf.core, owner, 0, &mask);
			s->active_ways = mask;
			s->bridge_count = f->bridges;
		}
		s->spm_status = cf.backend == CF_BACKEND_HW ? csr_read(CF_CSR_SPM_STATUS) : 0;
		s->pending_bridges = CF_SPM_STATUS_PENDING(s->spm_status);
		s->trap_count = current->thread.cf.fault_count;
		s->spill_count = f->spills;
		return 0;
	}
	}
	return -ENOTTY;
}

static int cf_copy_in(void *dst, u64 uaddr, u32 bytes)
{
	return copy_from_user(dst, (const void __user *)(uintptr_t)uaddr, bytes) ? -EFAULT : 0;
}

static long cf_ioctl(struct file *filp, unsigned int cmd, unsigned long arg)
{
	union {
		struct cf_caps caps;
		struct cf_ioc_alloc alloc;
		struct cf_ioc_copy copy;
		struct cf_ioc_handle handle;
		struct cf_ioc_status status;
	} u;
	struct cf_file *f = filp->private_data;
	struct cfc_request req = {
		.owner = task_tgid(current) == f->tgid,
		.query = cmd == CF_IOC_QUERY_CAPS,
		.backend = cf.backend != CF_BACKEND_NONE,
		.uaddr = arg,
	};
	long ret;

	switch (cmd) {
	case CF_IOC_QUERY_CAPS: case CF_IOC_ALLOC: case CF_IOC_COPY_IN: case CF_IOC_COPY_OUT:
	case CF_IOC_FENCE: case CF_IOC_RELEASE: case CF_IOC_STATUS:
		req.bytes = _IOC_SIZE(cmd);
		break;
	}
	/* ABI-LNX-04 order; the request struct is copied without cf.lock held */
	ret = cfc_check_request(&req, cf_copy_in, &u);
	if (!ret) {
		mutex_lock(&cf.lock);
		ret = cf_do_ioctl(f, cmd, &u);
		mutex_unlock(&cf.lock);
	}
	if (!ret && (_IOC_DIR(cmd) & _IOC_READ) && copy_to_user((void __user *)arg, &u, req.bytes))
		ret = -EFAULT;	/* an ALLOC whose result cannot be returned is undone at close/exec */
	if (ret) {
		mutex_lock(&cf.lock);
		cf_count_err(ret);
		mutex_unlock(&cf.lock);
	}
	return ret;
}

static int cf_open(struct inode *inode, struct file *filp)
{
	struct cf_file *f = kzalloc(sizeof(*f), GFP_KERNEL);
	struct cf_file *o;

	if (!f)
		return -ENOMEM;
	INIT_LIST_HEAD(&f->backings);
	f->tgid = get_pid(task_tgid(current));
	mutex_lock(&cf.lock);
	do {	/* a non-zero OWNER_ID unique among open descriptions */
		if (!++cf.next_owner)
			cf.next_owner = 1;
		f->owner_id = cf.next_owner;
		list_for_each_entry(o, &cf.files, node)
			if (o->owner_id == f->owner_id)
				f->owner_id = 0;
	} while (!f->owner_id);
	list_add(&f->node, &cf.files);
	mutex_unlock(&cf.lock);
	filp->private_data = f;
	return nonseekable_open(inode, filp);
}

static int cf_release(struct inode *inode, struct file *filp)
{
	struct cf_file *f = filp->private_data;
	struct cf_backing *b, *tmp;
	unsigned int n;

	mutex_lock(&cf.lock);
	n = cf_release_file_handles(f);
	cf.close_release += n;
	list_del(&f->node);
	mutex_unlock(&cf.lock);
	if (n)
		pr_debug("close: released %u handle(s) of owner %u\n", n, f->owner_id);
	list_for_each_entry_safe(b, tmp, &f->backings, node) {
		free_pages_exact(b->buf, b->bytes);
		kfree(b);
	}
	put_pid(f->tgid);
	kfree(f);
	return 0;
}

static int cf_exec_notify(struct notifier_block *nb, unsigned long action, void *data)
{
	struct task_struct *tsk = data;
	struct cf_file *f;
	unsigned int n = 0;

	mutex_lock(&cf.lock);
	list_for_each_entry(f, &cf.files, node)
		if (f->tgid == task_tgid(tsk))
			n += cf_release_file_handles(f);
	cf.exec_release += n;
	mutex_unlock(&cf.lock);
	return NOTIFY_OK;
}

static struct notifier_block cf_exec_nb = { .notifier_call = cf_exec_notify };

static const struct file_operations cf_fops = {
	.owner = THIS_MODULE,
	.open = cf_open,
	.release = cf_release,
	.unlocked_ioctl = cf_ioctl,
	.compat_ioctl = compat_ptr_ioctl,
	.llseek = no_llseek,
};

/* ---------------------------------------------------------------- sysfs */
static ssize_t features_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct cf_caps c;

	mutex_lock(&cf.lock);
	cf_fill_caps(&c);
	mutex_unlock(&cf.lock);
	return sysfs_emit(buf,
		"uapi_version=0x%08x backend=%s%s hw_present=%d hw_reason=\"%s\" boot_mode=%s caps_flags=0x%x "
		"hardware_profile_id=0x%04x vlen_bits=%u l2_ways=%u way_bytes=%u min_normal_ways=%u "
		"spm_way_mask=0x%02x quota_ways=%u linux_label=%s\n",
		CF_UAPI_VERSION, cf_backend_name[cf.backend],
		cf.backend == CF_BACKEND_SWMODEL ? "(DIAGNOSTIC)" : "", cacheflex_hw.present, cacheflex_hw.reason,
		cacheflex_boot_mode(), c.flags, c.hardware_profile_id, c.vlen_bits, cf.core.g.l2_ways,
		cf.core.g.way_bytes, cf.core.g.min_normal_ways, cf.core.spm_way_mask, cf.core.g.quota_ways,
		cacheflex_rvv_enabled() ? "LINUX_RVV" : "LINUX_SCALAR_ONLY");
}
static DEVICE_ATTR_RO(features);

static ssize_t ways_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	unsigned int i, live = 0;
	u32 used;

	mutex_lock(&cf.lock);
	for (i = 0; i < CFC_MAX_HANDLES; i++)
		live += !!cf.core.h[i].gen;
	used = cf.core.used_way_mask;
	mutex_unlock(&cf.lock);
	return sysfs_emit(buf, "spm_way_mask=0x%02x used_way_mask=0x%02x live_handles=%u\n",
			  cf.core.spm_way_mask, used, live);
}
static DEVICE_ATTR_RO(ways);

static ssize_t counters_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	ssize_t n;

	mutex_lock(&cf.lock);
	n = sysfs_emit(buf,
		"alloc=%llu release=%llu release_preserve=%llu bridges=%llu spills=%llu exec_release=%llu "
		"close_release=%llu spm_trap=%lld spm_ops=%lld eproto=%llu eperm=%llu enotsup=%llu einval=%llu "
		"ebadf=%llu efault=%llu enospc=%llu eio=%llu\n",
		cf.alloc, cf.release, cf.release_preserve, cf.bridges, cf.spills, cf.exec_release,
		cf.close_release, (long long)atomic64_read(&cacheflex_cnt.spm_trap),
		(long long)atomic64_read(&cacheflex_cnt.spm_ops), cf.eproto, cf.eperm, cf.enotsup, cf.einval,
		cf.ebadf, cf.efault, cf.enospc, cf.eio);
	mutex_unlock(&cf.lock);
	return n;
}
static DEVICE_ATTR_RO(counters);

static struct attribute *cf_attrs[] = {
	&dev_attr_features.attr, &dev_attr_ways.attr, &dev_attr_counters.attr, NULL,
};
ATTRIBUTE_GROUPS(cf);

static struct miscdevice cf_misc = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = "cacheflex",
	.fops = &cf_fops,
	.mode = 0666,	/* ownership, quota and fork/exec policy are enforced per request */
	.groups = cf_groups,
};

/* ---------------------------------------------------------------- module */
static int __init cf_init(void)
{
	struct cfc_geom g = {
		.l2_ways = cacheflex_hw.max_l2_ways ?: CFC_MAX_WAYS,
		.way_bytes = cacheflex_hw.l2_sets ? cacheflex_hw.l2_sets * CFC_SLOT_BYTES : 65536,
		.min_normal_ways = 1,		/* spm.geometry.min_normal_ways */
		.max_spm_ways = 7,		/* spm.geometry.max_spm_ways */
		.quota_ways = quota_ways,
	};
	int err;

	mutex_init(&cf.lock);
	INIT_LIST_HEAD(&cf.files);
	if (g.l2_ways > CFC_MAX_WAYS || cfc_init(&cf.core, &g)) {
		pr_err("unsupported L2 geometry ways=%u way_bytes=%u\n", g.l2_ways, g.way_bytes);
		return -EINVAL;
	}
	if (cacheflex_hw.present) {
		cf.backend = CF_BACKEND_HW;
	} else if (swmodel) {
		cf.swmem = vzalloc((size_t)g.l2_ways * g.way_bytes);
		if (!cf.swmem)
			return -ENOMEM;
		cf.backend = CF_BACKEND_SWMODEL;
	}
	err = cacheflex_register_exec_notifier(&cf_exec_nb);
	if (err)
		goto fail;
	err = misc_register(&cf_misc);
	if (err) {
		cacheflex_unregister_exec_notifier(&cf_exec_nb);
		goto fail;
	}
	pr_info("/dev/cacheflex UAPI %u.%u backend=%s ways=%u x %u B spm_way_mask=0x%02x quota_ways=%u\n",
		CF_UAPI_VERSION >> 16, CF_UAPI_VERSION & 0xffff, cf_backend_name[cf.backend], g.l2_ways,
		g.way_bytes, cf.core.spm_way_mask, cf.core.g.quota_ways);
	if (cf.backend == CF_BACKEND_NONE)
		pr_info("CacheFlex hardware absent (%s): every ioctl except QUERY_CAPS fails closed with EOPNOTSUPP\n",
			cacheflex_hw.reason);
	else if (cf.backend == CF_BACKEND_SWMODEL)
		pr_warn("DIAGNOSTIC software SPM model (swmodel=1, hardware absent: %s): not CacheFlex hardware, never qualification evidence\n",
			cacheflex_hw.reason);
	return 0;
fail:
	vfree(cf.swmem);
	return err;
}

static void __exit cf_exit(void)
{
	misc_deregister(&cf_misc);
	cacheflex_unregister_exec_notifier(&cf_exec_nb);
	vfree(cf.swmem);
	pr_info("/dev/cacheflex unloaded (alloc=%llu release=%llu)\n", cf.alloc, cf.release);
}

module_init(cf_init);
module_exit(cf_exit);
MODULE_DESCRIPTION("SZ330 CacheFlex SPM driver (/dev/cacheflex)");
MODULE_LICENSE("GPL");
