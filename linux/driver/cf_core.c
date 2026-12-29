// SPDX-License-Identifier: GPL-2.0
/* /dev/cacheflex policy core; see cf_core.h (shared by the module and host tests) */
#include "cf_core.h"

#define CFC_VERSION		0x00010000u	/* CF_UAPI_VERSION: major 1, minor 0 */

#ifdef __KERNEL__
#include <linux/string.h>
#else
#include <string.h>
#endif

int cfc_init(struct cfc_state *s, const struct cfc_geom *g)
{
	cfc_u32 first, w;

	memset(s, 0, sizeof(*s));
	if (!g->l2_ways || g->l2_ways > CFC_MAX_WAYS || !g->way_bytes || g->way_bytes % CFC_SLOT_BYTES ||
	    g->min_normal_ways >= g->l2_ways || !g->max_spm_ways)
		return -EINVAL;
	s->g = *g;
	/* the lowest ways stay normal cache: at least min_normal_ways, at most max_spm_ways SPM */
	first = g->l2_ways - g->max_spm_ways;
	if (g->max_spm_ways > g->l2_ways || first < g->min_normal_ways)
		first = g->min_normal_ways;
	for (w = first; w < g->l2_ways; w++)
		s->spm_way_mask |= 1u << w;
	if (s->g.quota_ways > g->l2_ways - first || !s->g.quota_ways)
		s->g.quota_ways = g->l2_ways - first;
	s->next_gen = 1;
	return 0;
}

int cfc_version_compat(cfc_u32 version, cfc_u32 supported)
{
	return version >> 16 == supported >> 16 && (version & 0xffffu) <= (supported & 0xffffu) ? 0 : -EPROTO;
}

int cfc_check_version(cfc_u32 version)
{
	return cfc_version_compat(version, CFC_VERSION);
}

int cfc_check_request(const struct cfc_request *r, cfc_copy_in_fn copy_in, void *buf)
{
	cfc_u32 version;
	int err;

	if (!r->owner)
		return -EPERM;
	if (!r->bytes)
		return -ENOTTY;
	if (copy_in(&version, r->uaddr, sizeof(version)))
		return -EFAULT;
	err = cfc_check_version(version);
	if (err)
		return err;
	memcpy(buf, &version, sizeof(version));
	if (r->query)
		return 0;
	if (!r->backend)
		return -EOPNOTSUPP;
	if (copy_in((char *)buf + sizeof(version), r->uaddr + sizeof(version), r->bytes - (cfc_u32)sizeof(version)))
		return -EFAULT;
	return 0;
}

int cfc_reserved_zero(const cfc_u64 *r, unsigned int n)
{
	while (n--)
		if (r[n])
			return -EINVAL;
	return 0;
}

static cfc_u32 run_mask(cfc_u32 first, cfc_u32 n)
{
	return ((1u << n) - 1u) << first;
}

void cfc_tgid_span(const struct cfc_state *s, cfc_u64 tgid, cfc_u64 *lo, cfc_u64 *hi)
{
	cfc_u32 m = 0, w, first = CFC_MAX_WAYS, last = 0;
	unsigned int i;

	for (i = 0; i < CFC_MAX_HANDLES; i++)
		if (s->h[i].gen && s->h[i].tgid == tgid)
			m |= run_mask(s->h[i].first_way, s->h[i].nways);
	for (w = 0; w < CFC_MAX_WAYS; w++) {
		if (m & (1u << w)) {
			if (first == CFC_MAX_WAYS)
				first = w;
			last = w;
		}
	}
	if (!m) {
		*lo = *hi = 0;
		return;
	}
	*lo = (cfc_u64)first * s->g.way_bytes;
	*hi = (cfc_u64)(last + 1) * s->g.way_bytes;
}

/* way span [lo, hi] of every other process, as a mask of ways inside some foreign span */
static cfc_u32 foreign_span_mask(const struct cfc_state *s, cfc_u64 tgid)
{
	cfc_u32 m = 0;
	unsigned int i, j;

	for (i = 0; i < CFC_MAX_HANDLES; i++) {
		cfc_u64 lo, hi;

		if (!s->h[i].gen || s->h[i].tgid == tgid)
			continue;
		for (j = 0; j < i; j++)	/* one span per foreign tgid */
			if (s->h[j].gen && s->h[j].tgid == s->h[i].tgid)
				break;
		if (j < i)
			continue;
		cfc_tgid_span(s, s->h[i].tgid, &lo, &hi);
		m |= run_mask((cfc_u32)(lo / s->g.way_bytes), (cfc_u32)((hi - lo) / s->g.way_bytes));
	}
	return m;
}

int cfc_alloc(struct cfc_state *s, cfc_u64 owner, cfc_u64 tgid, cfc_u32 flags, cfc_u64 bytes,
	      struct cfc_handle **out)
{
	cfc_u32 nways, used = 0, mine = 0, foreign, first, w;
	struct cfc_handle *h = 0;
	unsigned int i;

	*out = 0;
	if (flags || !bytes || bytes > (cfc_u64)s->g.l2_ways * s->g.way_bytes)
		return -EINVAL;
	nways = (cfc_u32)((bytes + s->g.way_bytes - 1) / s->g.way_bytes);
	cfc_count(s, 0, tgid, &mine);
	for (w = 0; w < CFC_MAX_WAYS; w++)
		used += !!(mine & (1u << w));
	if (used + nways > s->g.quota_ways)
		return -ENOSPC;
	for (i = 0; i < CFC_MAX_HANDLES && !h; i++)
		if (!s->h[i].gen)
			h = &s->h[i];
	if (!h)
		return -ENOSPC;
	foreign = foreign_span_mask(s, tgid);
	for (first = 0; first + nways <= s->g.l2_ways; first++) {
		cfc_u32 m = run_mask(first, nways), all = mine | m, lo = CFC_MAX_WAYS, hi = 0;

		if ((m & ~s->spm_way_mask) || (m & s->used_way_mask) || (m & foreign))
			continue;
		for (w = 0; w < CFC_MAX_WAYS; w++) {
			if (all & (1u << w)) {
				if (lo == CFC_MAX_WAYS)
					lo = w;
				hi = w;
			}
		}
		/* the process's ways stay one contiguous run outside every foreign span */
		if (all != run_mask(lo, hi - lo + 1) || (run_mask(lo, hi - lo + 1) & foreign))
			continue;
		memset(h, 0, sizeof(*h));
		h->gen = s->next_gen++;
		if (!s->next_gen)
			s->next_gen = 1;	/* 0 marks a free slot */
		h->first_way = first;
		h->nways = nways;
		h->owner = owner;
		h->tgid = tgid;
		h->bytes = bytes;
		h->win = (bytes + CFC_SLOT_BYTES - 1) & ~(cfc_u64)(CFC_SLOT_BYTES - 1);
		s->used_way_mask |= m;
		*out = h;
		return 0;
	}
	return -ENOSPC;
}

cfc_u64 cfc_handle_value(const struct cfc_state *s, const struct cfc_handle *h)
{
	return ((cfc_u64)h->gen << 32) | (cfc_u64)(h - s->h + 1);
}

struct cfc_handle *cfc_lookup(struct cfc_state *s, cfc_u64 owner, cfc_u64 handle, int *err)
{
	cfc_u64 idx = handle & 0xffffffffu;
	cfc_u32 gen = (cfc_u32)(handle >> 32);
	struct cfc_handle *h;

	*err = -EBADF;
	if (!idx || idx > CFC_MAX_HANDLES || !gen)
		return 0;
	h = &s->h[idx - 1];
	if (h->gen != gen || h->owner != owner)
		return 0;
	*err = 0;
	return h;
}

int cfc_check_copy(const struct cfc_handle *h, cfc_u64 spm_off, cfc_u64 user_addr, cfc_u64 bytes)
{
	if (!bytes || bytes % CFC_SLOT_BYTES || spm_off % CFC_SLOT_BYTES || user_addr % CFC_SLOT_BYTES)
		return -EINVAL;
	if (spm_off >= h->win || bytes > h->win - spm_off)
		return -EINVAL;
	if (user_addr + bytes < user_addr)
		return -EFAULT;
	return 0;
}

cfc_u64 cfc_handle_base(const struct cfc_state *s, const struct cfc_handle *h)
{
	return (cfc_u64)h->first_way * s->g.way_bytes;
}

cfc_u32 cfc_handle_way_mask(const struct cfc_handle *h)
{
	return run_mask(h->first_way, h->nways);
}

void cfc_release(struct cfc_state *s, struct cfc_handle *h)
{
	s->used_way_mask &= ~cfc_handle_way_mask(h);
	memset(h, 0, sizeof(*h));
}

unsigned int cfc_count(const struct cfc_state *s, cfc_u64 owner, cfc_u64 tgid, cfc_u32 *way_mask)
{
	unsigned int i, n = 0;
	cfc_u32 m = 0;

	for (i = 0; i < CFC_MAX_HANDLES; i++) {
		const struct cfc_handle *h = &s->h[i];

		if (!h->gen || (owner ? h->owner != owner : h->tgid != tgid))
			continue;
		n++;
		m |= cfc_handle_way_mask(h);
	}
	if (way_mask)
		*way_mask = m;
	return n;
}
