/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * kzalloc_objs() arrived in Linux 7.0, and Ubuntu has carried it back to some
 * older kernels. pr_fmt is the driver's own, needed before the first include.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt
#include <linux/slab.h>
#ifndef kzalloc_objs
#define kzalloc_objs(v, n) kcalloc((n), sizeof(v), GFP_KERNEL)
#endif
