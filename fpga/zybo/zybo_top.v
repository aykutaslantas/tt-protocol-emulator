// zybo_top.v - Zybo Z7-20 demo of the protocol emulator.
// The chip (src/*.v, unchanged) runs at 40 MHz in the PL. The host SPI link comes from
// the Zynq PS through EMIO GPIO (bit-banged by fpga/zybo/bridge/main.c); the PC talks to
// the PS over the board's USB-UART. Device pins go to Pmod JC, JD, JE; JB mirrors the
// host SPI signals for a logic analyzer.
//
//   EMIO GPIO (PS pins 54..58):  [0] CS_n  [1] SCK  [2] MOSI  [3] MISO (in)  [4] rst_n
//   JC[7:0]  = uio[7:0]          = SM pins 8..15 (bidirectional, pull-up)
//   JD[6:0]  = uo_out[6:0]       = SM pins 0..6 (outputs)
//   JE[3:0]  = ui_in[3:0]        = SM pins 0..3 (inputs), JE[4] = ui_in[7] = SM pin 7 (input)
//   JB[4:0]  = CS_n, SCK, MOSI, MISO, rst_n (monitor only)
//   LED[0] MMCM locked, LED[1] chip out of reset, LED[2] host frame active, LED[3] 1 Hz
//   BTN0     reset (held: chip in reset)
`default_nettype none

module zybo_top (
    input  wire        sysclk,          // 125 MHz
    input  wire        btn0,
    output wire [3:0]  led,
    inout  wire [7:0]  jc,
    output wire [6:0]  jd,
    input  wire [4:0]  je,
    output wire [4:0]  jb,
    // Zynq PS (DDR and fixed MIO)
    inout  wire [14:0] DDR_addr,
    inout  wire [2:0]  DDR_ba,
    inout  wire        DDR_cas_n,
    inout  wire        DDR_ck_n,
    inout  wire        DDR_ck_p,
    inout  wire        DDR_cke,
    inout  wire        DDR_cs_n,
    inout  wire [3:0]  DDR_dm,
    inout  wire [31:0] DDR_dq,
    inout  wire [3:0]  DDR_dqs_n,
    inout  wire [3:0]  DDR_dqs_p,
    inout  wire        DDR_odt,
    inout  wire        DDR_ras_n,
    inout  wire        DDR_reset_n,
    inout  wire        DDR_we_n,
    inout  wire        FIXED_IO_ddr_vrn,
    inout  wire        FIXED_IO_ddr_vrp,
    inout  wire [53:0] FIXED_IO_mio,
    inout  wire        FIXED_IO_ps_clk,
    inout  wire        FIXED_IO_ps_porb,
    inout  wire        FIXED_IO_ps_srstb
);

  // ---------------- 40 MHz: 125 MHz x 8 / 25 ----------------
  wire clkfb, clk40_mmcm, clk40, locked;

  MMCME2_BASE #(
      .CLKIN1_PERIOD    (8.0),
      .DIVCLK_DIVIDE    (1),
      .CLKFBOUT_MULT_F  (8.0),      // VCO 1000 MHz
      .CLKOUT0_DIVIDE_F (25.0)      // 40.000 MHz
  ) u_mmcm (
      .CLKIN1   (sysclk),
      .CLKFBIN  (clkfb),
      .CLKFBOUT (clkfb),
      .CLKOUT0  (clk40_mmcm),
      .LOCKED   (locked),
      .RST      (1'b0),
      .PWRDWN   (1'b0),
      .CLKFBOUTB(), .CLKOUT0B(), .CLKOUT1(), .CLKOUT1B(), .CLKOUT2(), .CLKOUT2B(),
      .CLKOUT3(), .CLKOUT3B(), .CLKOUT4(), .CLKOUT5(), .CLKOUT6()
  );

  BUFG u_bufg (.I(clk40_mmcm), .O(clk40));

  // ---------------- Zynq PS: EMIO GPIO = host SPI link ----------------
  wire [4:0] gpio_o, gpio_t, gpio_i;

  design_1 u_ps (
      .DDR_addr(DDR_addr), .DDR_ba(DDR_ba), .DDR_cas_n(DDR_cas_n),
      .DDR_ck_n(DDR_ck_n), .DDR_ck_p(DDR_ck_p), .DDR_cke(DDR_cke), .DDR_cs_n(DDR_cs_n),
      .DDR_dm(DDR_dm), .DDR_dq(DDR_dq), .DDR_dqs_n(DDR_dqs_n), .DDR_dqs_p(DDR_dqs_p),
      .DDR_odt(DDR_odt), .DDR_ras_n(DDR_ras_n), .DDR_reset_n(DDR_reset_n),
      .DDR_we_n(DDR_we_n),
      .FIXED_IO_ddr_vrn(FIXED_IO_ddr_vrn), .FIXED_IO_ddr_vrp(FIXED_IO_ddr_vrp),
      .FIXED_IO_mio(FIXED_IO_mio), .FIXED_IO_ps_clk(FIXED_IO_ps_clk),
      .FIXED_IO_ps_porb(FIXED_IO_ps_porb), .FIXED_IO_ps_srstb(FIXED_IO_ps_srstb),
      .GPIO_0_tri_i(gpio_i), .GPIO_0_tri_o(gpio_o), .GPIO_0_tri_t(gpio_t)
  );

  wire host_cs_n = gpio_o[0];
  wire host_sck  = gpio_o[1];
  wire host_mosi = gpio_o[2];
  wire host_rstn = gpio_o[4];       // 0 after PS reset: chip held in reset until the bridge runs
  wire host_miso;

  assign gpio_i = {gpio_o[4], host_miso, gpio_o[2:0]};   // outputs read back as written

  // ---------------- the chip ----------------
  wire       rst_n = locked & ~btn0 & host_rstn;   // synchronized inside the chip
  wire [7:0] ui_in = {je[4], host_mosi, host_sck, host_cs_n, je[3:0]};
  wire [7:0] uo_out, uio_out, uio_oe, uio_in;

  tt_um_aykutaslantas_protoemu u_chip (
      .ui_in  (ui_in),
      .uo_out (uo_out),
      .uio_in (uio_in),
      .uio_out(uio_out),
      .uio_oe (uio_oe),
      .ena    (1'b1),
      .clk    (clk40),
      .rst_n  (rst_n)
  );

  assign host_miso = uo_out[7];
  assign jd        = uo_out[6:0];

  // uio: tri-state pads. Open drain works through pindirs: the SM drives 0 or releases.
  genvar i;
  generate
    for (i = 0; i < 8; i = i + 1) begin : g_uio
      IOBUF u_iobuf (.I(uio_out[i]), .T(~uio_oe[i]), .O(uio_in[i]), .IO(jc[i]));
    end
  endgenerate

  // ---------------- monitor and status ----------------
  assign jb = {host_rstn, host_miso, host_mosi, host_sck, host_cs_n};

  reg [24:0] blink = 25'd0;
  always @(posedge clk40) blink <= blink + 25'd1;            // bit 24: 40e6 / 2^25 = 1.2 Hz

  assign led = {blink[24], ~host_cs_n, rst_n, locked};

endmodule

`default_nettype wire
