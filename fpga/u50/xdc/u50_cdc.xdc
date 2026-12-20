# u50_cdc.xdc - clock-domain-crossing constraints of cf_u50_shell_top (U50_FPGA_HOST_SPEC.md BOARD-007..010).
#
# The shell has one clock (ap_clk).  The only asynchronous inputs are the HBM calibration / CATTRIP status
# levels, each resynchronized by a two-flop cf_u50_sync (ASYNC_REG also set in the RTL); their input ports
# are false-pathed in u50_kernel_timing.xdc.  report_cdc must show no Critical / Unsafe crossing.
set_property ASYNC_REG TRUE [get_cells -hierarchical -filter {NAME =~ "*u_sync_*/sync_q_reg*"}]

# Template - a second clock domain (e.g. a slower Ocelot core clock from a platform clock wizard) must be
# crossed only through synchronizers / asynchronous FIFOs and constrained explicitly, never left
# unconstrained or blanket false-pathed:
#   create_clock -name core_clk -period <ns> [get_ports core_clk]
#   set_max_delay -datapath_only -from [get_clocks ap_clk] -to [get_clocks core_clk] <min period ns>
#   set_max_delay -datapath_only -from [get_clocks core_clk] -to [get_clocks ap_clk] <min period ns>
#   set_bus_skew -from [get_cells <gray-coded pointer regs>] -to [get_cells <sync stage 1>] <min period ns>
#   set_property ASYNC_REG TRUE [get_cells <every synchronizer stage>]
