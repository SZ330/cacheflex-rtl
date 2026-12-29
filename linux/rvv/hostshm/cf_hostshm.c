// SPDX-License-Identifier: GPL-2.0
/*
 * /dev/cf_hostshm - TEST-ONLY module for LNX-T13, the host <-> Linux guest handoff through HOST_SHARED.
 *
 * It is separate from /dev/cacheflex, is loaded by the LNX-T13 program only, and gives root (mode 0600) exactly one
 * range of physical memory: the HOST_SHARED region, and only if the device tree reserves it as `no-map`.  So there is
 * no other kernel mapping of it, and /dev/mem stays off.  The interface is in cf_hostshm_uapi.h.
 *
 * Host DMA goes to HBM behind the guest's caches (ISA_ABI_SPEC.md section 5).  This SoC has no cache-block
 * instructions; what it has is the Flush64 register of the inclusive L2, which writes a dirty line back, then drops it
 * from L2 and L1.  The module therefore also maps the L2 control page, for that register alone and only on a core without
 * Zicbom (contracts/decision_log.md R16).  Because the register always writes back first, dropping a line that the guest
 * had dirtied would overwrite the host's data: hence the ownership rule in hs_write().
 */
#define pr_fmt(fmt) "cf_hostshm: " fmt

#include <linux/fs.h>
#include <linux/io.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/sched.h>
#include <linux/uaccess.h>
#include <asm/unaligned.h>

#include "cacheflex_memmap.h"
#include "cf_hostshm_uapi.h"
#include "u50_handoff.h"

#define L2_FLUSH64 0x200

static unsigned int skip;
module_param(skip, uint, 0400);
MODULE_PARM_DESC(skip, "NEGATIVE CONTROL, on the two data windows: 1 = CF_HOSTSHM_DISCARD does nothing, 2 = CF_HOSTSHM_CLEAN does nothing");

static u8 *region;		/* HOST_SHARED, write-back */
static void __iomem *l2;

/* ------------------------------------------------------------------ ranges */
static bool in_region(u64 off, u64 bytes)
{
	return bytes <= CF_MM_HOST_SHARED_SIZE && off <= CF_MM_HOST_SHARED_SIZE - bytes;
}

static bool overlaps(u64 off, u64 bytes, u64 base, u64 size)
{
	return off < base + size && base < off + bytes;
}

static bool guest_owns(u64 off, u64 bytes)
{
	return (off >= U50_HO_GUEST_CTL && off + bytes <= U50_HO_GUEST_CTL + U50_HO_PAGE) ||
	       (off >= U50_HO_G2H && off + bytes <= U50_HO_G2H + U50_HO_WINDOW);
}

static bool guest_owns_some(u64 off, u64 bytes)
{
	return overlaps(off, bytes, U50_HO_GUEST_CTL, U50_HO_PAGE) || overlaps(off, bytes, U50_HO_G2H, U50_HO_WINDOW);
}

/* ------------------------------------------------------------------ cache */
static void flush_lines(u32 off, u32 bytes)
{
	u32 i;

	mb();		/* the guest's stores to these lines come first */
	for (i = 0; i < bytes; i += U50_HO_LINE) {
		writeq(CF_MM_HOST_SHARED_BASE + off + i, l2 + L2_FLUSH64);
		if (!(i & (U50_HO_PAGE - 1)))
			cond_resched();
	}
	mb();		/* the register answers when the line is out: nothing after this sees an old copy */
}

/* ------------------------------------------------------------------ SHA-256 (the guest kernel has no library copy) */
static const u32 K[64] = {
	0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
	0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
	0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
	0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
	0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
	0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
	0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
	0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
};

static void sha_block(u32 h[8], const u8 *p)
{
	u32 w[64], s[8], t1, t2;
	int i;

	for (i = 0; i < 16; i++)
		w[i] = get_unaligned_be32(p + 4 * i);
	for (; i < 64; i++)
		w[i] = w[i - 16] + w[i - 7] + (ror32(w[i - 15], 7) ^ ror32(w[i - 15], 18) ^ w[i - 15] >> 3) +
		       (ror32(w[i - 2], 17) ^ ror32(w[i - 2], 19) ^ w[i - 2] >> 10);
	memcpy(s, h, sizeof(s));
	for (i = 0; i < 64; i++) {
		t1 = s[7] + (ror32(s[4], 6) ^ ror32(s[4], 11) ^ ror32(s[4], 25)) + ((s[4] & s[5]) ^ (~s[4] & s[6])) +
		     K[i] + w[i];
		t2 = (ror32(s[0], 2) ^ ror32(s[0], 13) ^ ror32(s[0], 22)) +
		     ((s[0] & s[1]) ^ (s[0] & s[2]) ^ (s[1] & s[2]));
		memmove(s + 1, s, 7 * sizeof(s[0]));
		s[0] = t1 + t2;
		s[4] += t1;
	}
	for (i = 0; i < 8; i++)
		h[i] += s[i];
}

static void sha256(const u8 *p, u32 bytes, u8 out[32])
{
	u32 h[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
	u8 tail[128] = { 0 };
	u32 i, whole = bytes & ~63u, rest = bytes - whole, end = rest < 56 ? 64 : 128;

	for (i = 0; i < whole; i += 64) {
		sha_block(h, p + i);
		if (!(i & (U50_HO_PAGE - 1)))
			cond_resched();
	}
	memcpy(tail, p + whole, rest);
	tail[rest] = 0x80;
	put_unaligned_be64((u64)bytes * 8, tail + end - 8);
	for (i = 0; i < end; i += 64)
		sha_block(h, tail + i);
	for (i = 0; i < 8; i++)
		put_unaligned_be32(h[i], out + 4 * i);
}

/* ------------------------------------------------------------------ file */
static ssize_t hs_read(struct file *f, char __user *buf, size_t n, loff_t *pos)
{
	if (*pos < 0 || !in_region(*pos, n))
		return -EINVAL;
	if (copy_to_user(buf, region + *pos, n))
		return -EFAULT;
	*pos += n;
	return n;
}

static ssize_t hs_write(struct file *f, const char __user *buf, size_t n, loff_t *pos)
{
	if (*pos < 0 || !in_region(*pos, n))
		return -EINVAL;
	if (!guest_owns(*pos, n))
		return -EPERM;
	if (copy_from_user(region + *pos, buf, n))
		return -EFAULT;
	*pos += n;
	return n;
}

static long hs_ioctl(struct file *f, unsigned int cmd, unsigned long arg)
{
	void __user *u = (void __user *)arg;
	struct cf_hostshm_hash h;

	if (cmd != CF_HOSTSHM_CLEAN && cmd != CF_HOSTSHM_DISCARD && cmd != CF_HOSTSHM_HASH)
		return -ENOTTY;
	if (copy_from_user(&h.range, u, sizeof(h.range)))
		return -EFAULT;
	if (!h.range.bytes || !in_region(h.range.off, h.range.bytes))
		return -EINVAL;
	if (cmd == CF_HOSTSHM_HASH) {
		sha256(region + h.range.off, h.range.bytes, h.sha256);
		return copy_to_user(u, &h, sizeof(h)) ? -EFAULT : 0;
	}
	if ((h.range.off | h.range.bytes) & (U50_HO_LINE - 1))
		return -EINVAL;
	if (cmd == CF_HOSTSHM_CLEAN ? !guest_owns(h.range.off, h.range.bytes) :
				      guest_owns_some(h.range.off, h.range.bytes))
		return -EPERM;
	/* the control pages always work: the control has to fail on the data, not on a guest that waits for ever */
	if (h.range.off < U50_HO_H2G || !(skip & (cmd == CF_HOSTSHM_CLEAN ? 2 : 1)))
		flush_lines(h.range.off, h.range.bytes);
	return 0;
}

static const struct file_operations hs_fops = {
	.owner = THIS_MODULE,
	.read = hs_read,
	.write = hs_write,
	.unlocked_ioctl = hs_ioctl,
	.llseek = default_llseek,
};

static struct miscdevice hs_dev = {
	.minor = MISC_DYNAMIC_MINOR,
	.name = CF_HOSTSHM_NAME,
	.fops = &hs_fops,
	.mode = 0600,
};

/* ------------------------------------------------------------------ module */
/* the region must be reserved in the device tree, and reserved as no-map: then the kernel has no mapping of its own */
static int find_region(void)
{
	struct device_node *top = of_find_node_by_path("/reserved-memory"), *n;
	int r = -ENODEV;

	for_each_child_of_node(top, n) {
		struct resource res;

		if (of_address_to_resource(n, 0, &res) || res.start != CF_MM_HOST_SHARED_BASE)
			continue;
		if (resource_size(&res) >= CF_MM_HOST_SHARED_SIZE && of_property_read_bool(n, "no-map"))
			r = 0;
	}
	of_node_put(top);
	return r;
}

/* A core with cache-block instructions needs no L2 control page.  The device tree is asked, not the kernel: the kernel
 * hides a Zicbom without a block size.  A core whose ISA is not known counts as one that has it. */
static bool has_zicbom(void)
{
	struct device_node *cpu;
	const char *isa;

	for_each_of_cpu_node(cpu) {
		if (of_property_read_string(cpu, "riscv,isa", &isa) || strstr(isa, "zicbom")) {
			of_node_put(cpu);
			return true;
		}
	}
	return false;
}

static int find_l2(void)
{
	struct device_node *n = of_find_compatible_node(NULL, NULL, "sifive,inclusivecache0");
	struct resource res;
	u32 line = 0;
	int r = -ENODEV;

	if (n && !of_address_to_resource(n, 0, &res) && res.start == CF_MM_L2_CTRL_BASE &&
	    resource_size(&res) == CF_MM_L2_CTRL_SIZE && !of_property_read_u32(n, "cache-block-size", &line) &&
	    line == U50_HO_LINE)
		r = 0;
	of_node_put(n);
	return r;
}

static int __init hs_init(void)
{
	int r;

	BUILD_BUG_ON(U50_HO_END > CF_MM_HOST_SHARED_SIZE);
	r = find_region();
	if (r) {
		pr_err("the device tree does not reserve HOST_SHARED as no-map\n");
		return r;
	}
	if (has_zicbom()) {
		pr_err("this core has Zicbom: the L2 control page is for cores without it\n");
		return -ENODEV;
	}
	r = find_l2();
	if (r) {
		pr_err("no inclusive L2 with 64-byte lines: no way to clean or discard a line\n");
		return r;
	}
	region = memremap(CF_MM_HOST_SHARED_BASE, CF_MM_HOST_SHARED_SIZE, MEMREMAP_WB);
	l2 = ioremap(CF_MM_L2_CTRL_BASE, CF_MM_L2_CTRL_SIZE);
	r = region && l2 ? misc_register(&hs_dev) : -ENOMEM;
	if (r) {
		if (l2)
			iounmap(l2);
		if (region)
			memunmap(region);
		return r;
	}
	pr_info("TEST ONLY: HOST_SHARED 0x%llx+0x%llx for root\n", CF_MM_HOST_SHARED_BASE, CF_MM_HOST_SHARED_SIZE);
	if (skip)
		pr_warn("NEGATIVE CONTROL skip=%u: this run is no evidence of a working handoff\n", skip);
	return 0;
}

static void __exit hs_exit(void)
{
	misc_deregister(&hs_dev);
	iounmap(l2);
	memunmap(region);
}

module_init(hs_init);
module_exit(hs_exit);
MODULE_DESCRIPTION("TEST ONLY: HOST_SHARED handoff for LNX-T13");
MODULE_LICENSE("GPL");
