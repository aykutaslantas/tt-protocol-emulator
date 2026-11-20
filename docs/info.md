<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

Work in progress. Currently a fixed UART transmitter that repeatedly sends a test
string on uo[0]. This will become a programmable protocol emulator built from
PIO-like state machines

## How to test

Connect a USB-UART adapter's RX pin to uo[0] (3.3V logic), open a terminal at
115200 baud, 8N1.


## External hardware

USB-UART adapter (3.3V).
