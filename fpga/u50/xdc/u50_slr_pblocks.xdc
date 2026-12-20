# u50_slr_pblocks.xdc - SLR floorplan of cf_u50_shell_top on XCU50 (U50_FPGA_HOST_SPEC.md section 1 and
# BOARD-007..010: explicit SLR0 <-> SLR1 constraints).
#
# HBM is attached to SLR0, so the control block, the HBM guard and the HBM-side register slice live in
# SLR0; the guest (Ocelot core in Phase 4, the CFMG stub today) and its register slice live in SLR1.  The
# only SLR0 <-> SLR1 nets are the AXI4 paths between the register slices u_slr_guest and u_slr_hbm
# (cf_u50_axi_slice) and the run-control nets, each ending in a crossing register on the receiving side
# (cf_u50_xreg: u_xreg_to_guest in SLR1, u_xreg_from_guest in SLR0).  Under Flow A the installed
# platform's dynamic-region pblocks are authoritative; these whole-SLR pblocks bound the out-of-context
# implementation and give the per-SLR utilization of the receipts.  Applied after synthesis.
create_pblock pblock_slr0
resize_pblock [get_pblocks pblock_slr0] -add SLR0
add_cells_to_pblock [get_pblocks pblock_slr0] [get_cells {u_hreg u_guard u_slr_hbm u_xreg_from_guest u_sync_cal u_sync_cattrip}]
add_cells_to_pblock [get_pblocks pblock_slr0] [get_cells -quiet {rst_n_q_reg hbm_ready_q_reg}]

create_pblock pblock_slr1
resize_pblock [get_pblocks pblock_slr1] -add SLR1
add_cells_to_pblock [get_pblocks pblock_slr1] [get_cells {u_slr_guest u_xreg_to_guest g_guest_stub.u_guest}]
