#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# unicorn_smoke.py — minimal 20-line proof that the installed unicorn
# wheel can run Cortex-M Thumb code (expects: prints 42). The real test
# base is the oracle pipeline: `unicorn_trace.py <cpu>` +
# `crosscheck_uc.py <cpu>`. Keep this file dead simple — it is the
# first thing to run when "is unicorn broken at all?" needs an answer.
#
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB
from unicorn.arm_const import (
    UC_CPU_ARM_CORTEX_M33,
    UC_ARM_REG_R0,
)

uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)

# Cortex-M33 auswählen
uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)

# RAM abbilden
uc.mem_map(0x08000000, 0x10000)

# Beispiel: MOVS R0, #42
uc.mem_write(0x08000000, bytes([0x2A, 0x20]))

# Thumb-Code ausführen (Startadresse ungerade!)
uc.emu_start(0x08000001, 0x08000002)

print(uc.reg_read(UC_ARM_REG_R0))
