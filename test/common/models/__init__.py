# SPDX-License-Identifier: Apache-2.0
"""
Protokol cihaz modelleri: cipin karsisindaki cihazlarin (LED, sensor, bus target...)
davranisi. Her modelin cekirdegi framework'ten bagimsizdir (sadece "su zamanda hat su
seviyeye gecti" bilgisini alir); ayni model hem cocotb testlerinde (RTL) hem de ISS
testlerinde (tools/tests) kullanilir. cocotb'ye ozel ince sarmalayicilar her modelin
kendi dosyasindadir.
"""
