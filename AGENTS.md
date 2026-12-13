# AGENTS.md — M5Tab-Macintosh

Hardware guardrails, firmware architecture invariants, build/flash workflows, and host test procedures for `M5Tab-Macintosh` (Basilisk II 68k Macintosh emulator for ESP32-P4 boards: M5Stack Tab5 and Waveshare ESP32-P4-WIFI6-Touch-LCD-10.1).

---

## 1. Hardware & Flashing Safety Rules

- **Match ESP32-P4 silicon revision before flashing:**
  - Pre-v3 silicon (e.g., rev v1.3, 360 MHz max): use `-e esp32p4_pioarduino` (Tab5) or `-e waveshare_p4_101`. Never flash `*_rev3` (400 MHz) onto pre-v3 silicon — it panics with an illegal instruction in the bootloader.
  - Rev v3.1+ silicon: use `-e esp32p4_pioarduino_rev3` or `-e waveshare_p4_101_rev3`.
- **Preserve NVS (`0x9000–0xdfff`) during development flashes:** Flash only the app image at `0x10000` (`.pio/build/<env>/firmware.bin`) unless intentionally replacing the bootloader/partition table. A merged `0x0` flash wipes NVS, including the saved Mac RTC clock (`basilisk-clock/seconds`).
- **Shut down Mac OS cleanly before resetting, flashing, or pulling the microSD card:**
  - Always attach with `--no-reset` when using `tools/mac_control.py` against a running Macintosh.
  - Shut down via **Special → Shut Down** in Finder and verify `boot-status` reports `"phase": "stopped"` before entering preboot, flashing, or removing SD media.
- **USB ports on Tab5:**
  - **USB-C** is ESP32-P4 USB-Serial-JTAG (`FS_PHY1`) — used for `@B2` serial automation, logs, and `esptool` flashing. Cannot act as USB Mass Storage.
  - **USB-A** is USB-OTG HS (`HS_PHY`) — used for USB HID keyboards/mice/hubs while running and preboot **USB Disk** (TinyUSB MSC) mode.
- **Ground-truth screenshots:** Use `tools/mac_control.py --no-reset screenshot --panel` (1280×720 scanout readback) when verifying display/scaling correctness; guest framebuffer HTTP captures (`/frame/<token>`, 640×360) are fast for automation/recording but do not catch panel scanout issues.
- **Recovery mode caveat:** Unexpected resets (panic, WDT, brownout, or `/basilisk_recovery.txt`) enter Startup Settings recovery mode and can reset defaults. Always inspect `boot-get` after a recovery boot.

---

## 2. Firmware Architecture & Key Fork Invariants

- **Internal SRAM DMA headroom (`16 MB` guest RAM support):**
  - Keep ≥192 KB free internal SRAM headroom before placing `cpufunctbl` (`src/basilisk/uae_cpu/basilisk_glue.cpp`) or `mem_banks` (`src/basilisk/uae_cpu/memory.cpp`) in internal SRAM; spill to PSRAM on ESP32-P4 so SDMMC, USB, and Wi-Fi DMA allocations do not hit `ESP_ERR_NO_MEM` (`0x101`).
  - Preallocate the 16 KB, 128-byte-aligned internal DMA transfer buffer early in `SysInit()` (`src/basilisk/sys_esp32.cpp` / `native_guest_image.h`) and keep `RAMBaseHost` 128-byte aligned in PSRAM (`src/basilisk/main_esp32.cpp`).
- **Storage & boot fast paths:**
  - `src/basilisk/hfs_boot.cpp`: `HfsCanDeferBootCheck()` accepts `drAtrb == 0x0800` in addition to `0x0000` so unclean Mac OS 8.1 shutdowns do not fall into `disk-with-?`.
  - `NativeGuestImage` precomputes a FAT32 LBA extent map (bypassing `O(N)` `f_lseek`) and uses a dynamic 4 MB PSRAM 16 KB set-associative block + read-ahead cache.
  - Dual CD-ROM (`cdrom` and `cdrom2`) support is wired through preboot UI, NVS/prefs, `boot-get`/`boot-set`, and `cdrom.cpp`. Note that `cdrom.cpp` (`find_hfs_partition()`) requires an Apple Partition Map (`'PM'` entry with type `"Apple_HFS"`) in blocks `0..63`; raw unpartitioned HFS volumes will not mount as CD-ROMs.
- **68040 FPU (`native fp80`):**
  - Uses a native 80-bit extended (`fp80`) FPU backend (preserving full 64-bit significand precision required by `Q650.ROM` `_FP68K` `extended80 → comp64` / Mac OS 8.1 Platinum scrollbars, `FINT`, and `FSCALE`).
  - **Espressif `riscv32` newlib `libm.a` warning:** Never call newlib `*l` math functions (`truncl`, `floorl`, `ceill`, `ldexpl`, etc.) — they are self-recursive stubs in `toolchain-riscv32-esp` that overflow `loopTask`'s stack.
- **CPU / AOT / Time Manager / Display fast paths:**
  - Accelerated Mac OS 8.1 `_BlockMove` / `_BlockMoveData` and swap-free `MOVE16`.
  - Short-circuited `AotHandleCpusha` PSRAM scans and inline 32-bit `Mac2HostAddr` fast path.
  - Sparse/unchanged palette updates skip redundant full-screen redraws.
  - Mac Extended Time Manager runs on `esp_timer` with a 64-slot static `TMDesc` pool.
  - `default_xlate()` (`src/basilisk/uae_cpu/memory.cpp`) logs faulting address, registers (`PC`, `SR`, `D0–D7`, `A0–A7`), code bytes, and stack on guest crashes.
- **Guest RTC clock & `@B2 CLOCK`:**
  - In `M68K_EMUL_OP_CLKNOMEM` (`src/basilisk/emul_op.cpp`), `reg < 0x08` RTC writes must read the byte from `(r->d[1] >> 16) & 0xff` (not `r->d[2]`, which holds leftover `0x3a` and corrupts the clock to `12/15/34`).
  - `TimerSetDateTime(uint32_t)` and `@B2 CLOCK` / `@B2 CLOCK GET` / `@B2 CLOCK SET <mac_epoch_1904_seconds>` persist guest time to NVS (`basilisk-clock/seconds`), also working around Mac OS 8.1 Date & Time control panel's Y2020 UI wrap.
- **USB 2.0 hub host workaround (Tab5 USB-A):**
  - ESP-IDF's precompiled DWC2 Scatter-Gather DMA HCD lacks USB 2.0 split-transaction (TT) support (`IDFGH-16196`). `platformio.ini` + `src/basilisk/input_esp32.cpp` wrap `usb_dwc_hal_init`, `usb_dwc_hal_core_soft_reset`, and `hcd_port_command` (`-Wl,--wrap=...`) to latch `HCFG.FSLSSUPP = 1` before root port `POWER_ON`/`RESET` so USB 2.0 hubs enumerate at Full-Speed across plugs/hot-replugs without breaking preboot USB Disk device mode.
- **Wi-Fi NAT router (`net_router.cpp`):**
  - Bridges guest Ethernet over Wi-Fi (`10.0.2.0/24`, guest `10.0.2.15`, gateway `10.0.2.2`, DNS `10.0.2.3`) with proper TCP handshake sequencing, half-close handling, and queue backpressure.

---

## 3. Build, Flash & Test Commands

```sh
# Build firmware (pre-v3 Tab5)
pio run -e esp32p4_pioarduino

# Flash app partition only (preserves NVS at 0x9000)
python3 -m esptool --chip esp32p4 --port <PORT> --baud 921600 \
  write-flash 0x10000 .pio/build/esp32p4_pioarduino/firmware.bin

# Run host unit tests (compile + execute C++ & Python suites on host)
python3 -m unittest discover -s test -p 'test_*.py'

# Run a targeted host test suite
python3 -m unittest discover -s test -p 'test_storage.py' -v
python3 -m unittest discover -s test -p 'test_fpu_quad.py' -v
python3 -m unittest discover -s test -p 'test_timer_manager.py' -v
```

---

## 4. Privacy & Repo Hygiene

- Never commit Wi-Fi SSIDs/passwords, personal LAN IPs, serial ports, host usernames, ROM dumps, or copyrighted disk images.
- Keep commits modular and backed by host tests under `test/` whenever changing storage, FPU, RTC, display, AOT, timer, or networking logic.
