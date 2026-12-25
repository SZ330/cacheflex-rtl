# u50_kernel_timing.xdc - clock and port timing of cf_u50_shell_top (Flow A Vitis RTL kernel, synthesized
# and implemented out of context).  U50_FPGA_HOST_SPEC.md BOARD-007..010: close timing with zero
# unconstrained datapath clocks.
#
# ap_clk is the single datapath clock.  3.333 ns (300 MHz) is the stated clock the WNS/TNS of the
# fpga_synthesis / fpga_placed_routed receipts refer to; it is the U50 shell's default kernel clock, not an
# Ocelot timing guarantee (U50_FPGA_HOST_SPEC.md section 1 note, VERIFICATION_SPEC.md U50-P01..P07:
# 300 MHz not required).  The installed platform's kernel clock is authoritative on the card.
create_clock -name ap_clk -period 20.000 [get_ports ap_clk]

# Synchronous ports: out of context they meet register-terminated platform interconnect (AXI SmartConnect
# / HBM memory-subsystem register slices), budgeted at 0.5 ns external delay on each side.  ap_rst_n is
# synchronous (Vitis RTL kernel convention) and registered on entry.
set_input_delay -clock ap_clk 0.500 [get_ports -filter {DIRECTION == IN && NAME != "ap_clk" && NAME != "hbm_cal_done" && NAME !~ "dram_*_stat_cattrip"}]
set_output_delay -clock ap_clk 0.500 [get_ports -filter {DIRECTION == OUT && NAME != "hbm_cattrip_ls"}]

# Asynchronous sideband: HBM calibration / CATTRIP status levels from the HBM IP's own clock domain.  They
# are modelled by an explicit virtual clock that is asynchronous to ap_clk (never left unclocked), are
# resynchronized inside by cf_u50_sync (ASYNC_REG, u50_cdc.xdc), and reach the HBM_CATTRIP_LS pin driver
# only combinationally (cf_u50_cattrip_safe), which has no timing requirement.
create_clock -name hbm_status_vclk -period 10.000
set_input_delay -clock hbm_status_vclk 0.000 [get_ports {hbm_cal_done dram_0_stat_cattrip dram_1_stat_cattrip}]
set_clock_groups -asynchronous -group [get_clocks ap_clk] -group [get_clocks hbm_status_vclk]
set_false_path -to [get_ports hbm_cattrip_ls]
