// main.c - Zybo Z7-20 bridge: PC (USB-UART) <-> protocol emulator host SPI (EMIO GPIO).
// Bare-metal (standalone BSP) on Cortex-A9 #0. The PL side is fpga/zybo/zybo_top.v.
//
// UART protocol, PC -> bridge -> PC (115200 8N1, the board's USB-UART = PS UART1):
//   01 nH nL d[n]   ->  01 nH nL miso[n]   one CS_n-low SPI frame, n = 1..4096
//   02              ->  02                 chip reset: rst_n low 1 ms, then high
//   03              ->  03 'P' 'E'         ping
// Unknown command bytes are dropped, so the PC can resynchronise by sending pings.
//
// SPI: mode 0, MSB first, MISO sampled before the SCK rising edge (docs/host.md).
// GPIO registers are accessed directly (UG585 Appendix B) so the code does not depend on
// the XGpioPs driver API, which differs between Vitis versions.

#include <stdint.h>
#include "xil_io.h"
#include "xparameters.h"
#include "xuartps_hw.h"
#include "xtime_l.h"
#include "sleep.h"

#ifndef STDIN_BASEADDRESS
#define STDIN_BASEADDRESS  0xE0001000u      // PS UART1
#endif
#ifndef STDOUT_BASEADDRESS
#define STDOUT_BASEADDRESS 0xE0001000u
#endif

// PS GPIO, bank 2 = EMIO pins 54..85
#define GPIO_BASE     0xE000A000u
#define GPIO_DATA_2   (GPIO_BASE + 0x048u)  // output data
#define GPIO_DATA_2RO (GPIO_BASE + 0x068u)  // input (pin) value
#define GPIO_DIRM_2   (GPIO_BASE + 0x284u)  // 1 = output
#define GPIO_OEN_2    (GPIO_BASE + 0x288u)  // 1 = output enabled

// EMIO bits (zybo_top.v)
#define B_CS_N  (1u << 0)
#define B_SCK   (1u << 1)
#define B_MOSI  (1u << 2)
#define B_MISO  (1u << 3)
#define B_RST_N (1u << 4)
#define B_OUTS  (B_CS_N | B_SCK | B_MOSI | B_RST_N)

#define HALF_NS 250u                        // SCK half period: 2 MHz (isa.md 3.7: <= clk/8)
#define MAXN    4096u

static uint32_t gpio_out;                   // shadow of DATA_2
static XTime half_ticks;
static uint8_t buf[MAXN];

static void gpio_write(uint32_t v)
{
  gpio_out = v;
  Xil_Out32(GPIO_DATA_2, v);
  (void)Xil_In32(GPIO_DATA_2);              // read back: the write has reached the pin
}

static void wait_half(void)
{
  XTime t0, t;
  XTime_GetTime(&t0);
  do { XTime_GetTime(&t); } while (t - t0 < half_ticks);
}

static uint8_t uart_get(void)  { return XUartPs_RecvByte(STDIN_BASEADDRESS); }
static void    uart_put(uint8_t b) { XUartPs_SendByte(STDOUT_BASEADDRESS, b); }

static void spi_frame(uint8_t *data, uint32_t n)
{
  uint32_t v = gpio_out & ~(B_SCK | B_MOSI);
  gpio_write(v & ~B_CS_N);                  // CS_n low
  wait_half();
  v &= ~B_CS_N;
  for (uint32_t k = 0; k < n; k++) {
    uint8_t out = data[k], in = 0;
    for (int i = 7; i >= 0; i--) {
      v = (out >> i) & 1u ? (v | B_MOSI) : (v & ~B_MOSI);
      gpio_write(v);                        // MOSI changes while SCK is low
      wait_half();
      in = (uint8_t)((in << 1) | ((Xil_In32(GPIO_DATA_2RO) & B_MISO) ? 1u : 0u));
      gpio_write(v | B_SCK);                // rising edge: chip samples MOSI
      wait_half();
      gpio_write(v);                        // falling edge
    }
    data[k] = in;
  }
  wait_half();
  gpio_write(v | B_CS_N);                   // CS_n high
  wait_half();
}

static void chip_reset(void)
{
  gpio_write((gpio_out | B_CS_N) & ~(B_SCK | B_MOSI | B_RST_N));
  usleep(1000);
  gpio_write(gpio_out | B_RST_N);
  usleep(1000);
}

int main(void)
{
  half_ticks = (XTime)((uint64_t)COUNTS_PER_SECOND * HALF_NS / 1000000000u);
  if (half_ticks == 0) half_ticks = 1;

  gpio_write(B_CS_N);                       // CS_n high, SCK low, chip in reset
  Xil_Out32(GPIO_DIRM_2, B_OUTS);
  Xil_Out32(GPIO_OEN_2, B_OUTS);
  chip_reset();

  for (;;) {
    uint8_t cmd = uart_get();
    if (cmd == 0x01) {
      uint32_t n = (uint32_t)uart_get() << 8;
      n |= uart_get();
      if (n == 0 || n > MAXN) continue;     // bad length: drop, PC resyncs with ping
      for (uint32_t k = 0; k < n; k++) buf[k] = uart_get();
      spi_frame(buf, n);
      uart_put(0x01); uart_put((uint8_t)(n >> 8)); uart_put((uint8_t)n);
      for (uint32_t k = 0; k < n; k++) uart_put(buf[k]);
    } else if (cmd == 0x02) {
      chip_reset();
      uart_put(0x02);
    } else if (cmd == 0x03) {
      uart_put(0x03); uart_put('P'); uart_put('E');
    }
  }
}
