<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/logo-light.svg">
    <img alt="UniXNU" src="assets/logo-light.svg" width="200">
  </picture>
</p>

# UniXNU-fuxi

Device repository for the Xiaomi 13 (fuxi, SM8550). It holds the board file, kernel defconfigs, device scripts, drivers and package.

- [Documentation](https://unixnu.com)
- [Porting guide](https://unixnu.com/porting/)
- [Build](https://unixnu.com/building)

Build with the `unixnu` driver of [UniXNU](https://github.com/UniXNU/UniXNU).

## State

The fuxi port (`Platforms/Xiaomi/fuxiPkg`) starts through `fastboot boot` and reaches its boot manager with the firmware framebuffer. The board file and the ADT generator carry the values read from the stock firmware and the stock device tree.

On top of that the tree boots iPadOS 17.7.11 (iPad7,1 userland): NativeUfs mounts the OS/SystemOS windows from userdata, `sheng-data-persist=2` keeps a persistent Data-store window at the end of userdata, and the Adreno 740 presents the UI through NativeAdreno/NativeMetal. Everything is RAM boots (`fastboot boot`); the platform seed is not stored in the repository (`unique_chip_id = "required"`).

## Known-good boot arguments

Beyond the arguments the board generates, these are the fuxi-specific switches and why they are there:

| Argument | Why |
| --- | --- |
| `native-fuxi-ufs-root=1` | start NativeUfs from the root-device personality: publish the OS/SystemOS windows, authentication callback and root read path |
| `offline-legacy-*` + `offline-mobile-graphics-*` | offline legacy platform/power/display bring-up and the mobile graphics client/load path |
| `sheng-gpu-metal=1 sheng-fb-gpu=1 sheng-backlight=1 sheng-vsync=120` | Adreno 740 Metal, GPU scan-out hand-off, firmware backlight and the 120 Hz work-loop timer |
| `sheng-pmgr=2` | publish the original PMGR nub (mode 2) |
| `sheng-log=1` | write the boot/UFS log to the 32 MiB window reserved at the end of userdata |
| `sheng-data-persist=2` | enable the read/write persistent Data-store window (`NativeRamBlock` overlay) |
| `armcpu-spi-ipi=1` | start secondary CPUs using software-SPI IPIs |
| `sheng-disable-watchdogd=1 sheng-disable-jobs=... sheng-lite=1` | disable watchdogd and noisy/network-only daemons so launchd and SpringBoard can make progress |
| `qcom-usb-debug=1` | enable the fuxi USB debug adapter (`FuxiUsbCompat`) on top of `QcomXnuUsbDebug` |
| `-no_slto_panic` | avoid spinlock-timeout panics during early bring-up |

## Board values

| Item | Value | Source |
| --- | --- | --- |
| SoC | SM8550, Xiaomi 13 (`fuxi`) | `board.toml` |
| Target OS | iPad7,1 iPadOS 17.7.11, build 21H461 | `board.toml` |
| Defconfig | `fuxi_full_defconfig` | `board.toml` |
| CPU registers | `0,0x100,0x200,0x300,0x400,0x500,0x600,0x700` | `board.toml` |
| Root volume UUID | `04769D26-2CA0-4825-B443-E2E5F88300F2` | `board.toml` |
| UFS windows | OS + SystemOS from GPT `userdata` on LUN 0 | `board.toml` |
| UFS host controller | `0x1d84000`, apps SMMU `0x15000000`, stream id `0x60` | `BUILD-PROGRESS.md`, stock DTB |
| Chip id | `0x207` | `board.toml` |
| Platform seed | `unique-chip-id` is required and never committed | `board.toml` |
| Payload volume | `FUXIESP`, 176 MiB | `board.toml` |
| Owned memory | `0x130000000` | `board.toml` |
| Firmware | `Platforms/Xiaomi/fuxiPkg/fuxi.dsc`, config `fuxi` | `board.toml` |
| Boot image | header v0, payload in the kernel field, packed by `scripts/make-boot-image.py` | `board.toml [bootimg]`, `BUILD-PROGRESS.md` |

## Scripts

| Script | Purpose |
| --- | --- |
| `scripts/make-fuxi-adt.py` | Apple-format device tree for the first boot |
| `scripts/build-fuxi-verified-root-policy.py` | signed OS/SystemOS policy bundle for VerifiedRootProbe |
| `scripts/build-arm-driver.py` | compiles a generic driver against the XNU compile records |
| `scripts/prepare-fuxi-gmu.py` + `prepare-fuxi-gmu-votes.py` + `prepare-fuxi-command-db-oracle.py` | prepare the Adreno GMU, votes and command-db inputs for NativeAdreno |
| `scripts/build-native-legacy-display.py` | build the `NativeLegacyDisplay` archive |
| `scripts/build-sheng-platform-power.py` | build the `ShengPlatformPower` original-PMGR integration archive |
| `scripts/build-fuxi-stage-a-stubs.py` | build the `libFuxiStageAStubs.a` counters no built archive answers |
| `scripts/build-legacy-stub.py` | build the `libLegacyStub.a` probe entry points stage A links against |
| `scripts/build-fuxi-usb-debug.py` | build the `QcomXnuUsbDebug` archive |
| `scripts/audit-amfi-pmgr-contract.py` | audit the unchanged AMFI → PMGR boundary against the prelinked candidate |
| `scripts/audit-mobile-graphics-legacy.py` | audit the original `IOMobileGraphicsFamily` layout against the prelinked candidate |
| `scripts/read-sheng-log.py` | decode the UFS log window pulled from userdata |
| `scripts/make-original-system-trust.py` | assemble the original static/System trust bundle from the fetched IPSW components |
| `scripts/prepare-turnip-source.py` | fetch the pinned Mesa source, apply `patches/mesa/`, build the meson venv and bison |
| `scripts/make-boot-image.py` | assemble the v0 image this ABL boots: gzip(BootShim + firmware volume + payload) plus the device tree, with a placeholder ramdisk, and record what the image actually says |
| `scripts/test-make-boot-image.py` | exercise that assembly without an aarch64 toolchain, by substituting a shim of the same shape |
| `ci/decrypt-boot-image.sh` | decrypt a CI artifact with the recipient private key |

## The prelinked candidate

Two archives are built from the prelinked candidate rather than from the kernel objects: `ShengPlatformPower`
binds the original `ApplePMGR` slots, and `NativeLegacyDisplay` binds the original `IOMobileFramebufferLegacy`
slots. `unixnu build kernel` runs the archive builders before the link, and the prelink that writes the
candidate runs after it, so the candidate is at `out/fuxi/kernel/kernel.macho` with its plan in
`kernel.json` beside it.

A clean tree therefore takes two passes. The first pass writes a placeholder for each of those two archives
and reports `second_pass_required: true` in its `build-report.json`; the link finishes, the prelink writes the
candidate, and the second pass builds the real archives against it. The workflow runs the second pass when
either report asks for it, and refuses to build a boot image if the PMGR archive is still a placeholder after
two passes.

The candidate names under `build/native-prelink/` and `build/xnu-prelink/` are what earlier device
repositories staged by hand. Nothing in this tree writes them; they are still read, but only after the real
prelink output and only for a tree seeded with one.

## Wi-Fi inputs

The `Ath12kWifi` module is built into the display archive, and it needs two inputs that are not this
repository's to carry:

| Input | Where it comes from |
| --- | --- |
| `drivers/Ath12kWifiLegacy/deps/linux` | Linux v7.0.14, sparse: ath12k, MHI host, QRTR, QMI. `tools/fetch-sources.sh` clones it. |
| `drivers/Ath12kWifiLegacy/deps/freebsd` | FreeBSD releng/15.1 linuxkpi headers. The same script. |
| WCN7850 firmware (`amss.bin`, `m3.bin`, `board-2.bin`, `manifest.json`) | Extracted from the device; the directory is named by `FUXI_WIFI_FIRMWARE`. |

`build-native-legacy-display.py` builds the module only when both are present. With them, the archive carries
the driver objects, the in-kernel station and the embedded firmware. Without them it carries stub
definitions for the two probe entry points `LegacyDisplayProbe.cpp` calls, so the kernel still links and the
absence is stated in the build log rather than hidden — the archive is force-loaded, so those two names have
to resolve either way.

CI fetches the two source trees and caches them. The firmware is not public, so CI downloads it from the
`WIFI_FW_URL` repository variable (a tar or zip of that directory); when the variable is unset the run warns
and builds the stub variant instead of failing.

The firmware has to be this device's. `linux-firmware`'s `ath12k/WCN7850/hw2.0` is not a substitute:
`board-2.bin` carries the board's own calibration data, so another board's copy links, boots, and then never
associates. A stand-in that only makes the build pass is worse than no Wi-Fi at all, because the result gets
flashed before anyone finds out.

## The CI artifact

A run publishes one artifact, `fuxi-boot-image-encrypted-<attempt>`, holding `boot.img` and
`kernel.macho.gz` encrypted with a random 256-bit key, that key encrypted to the RSA public key in
[`ci/boot-image-recipient.pem`](ci/boot-image-recipient.pem), and a SHA-256 of each plaintext. The private
half is deliberately not in this repository: it is the one thing that opens a build, so it travels out of
band and a leak of the repository does not expose a boot image.

unpack it with the script next to the key:

```sh
ci/decrypt-boot-image.sh /path/to/recipient.key fuxi-boot-image-encrypted-1 out/
```

It decrypts the key first, then each file, and refuses to finish unless every plaintext matches the digest
the build published beside it - a wrong key and a truncated download both look like garbage bytes and both
should stop here rather than at the flashing step.

## Device support

The original iPadOS userland runs from the IPSW; the home screen and Settings are reached. This table records user-facing device support.

| Feature | State | Notes |
| --- | --- | --- |
| UEFI | ⚠️ | Mu-Silicium boot manager on the firmware framebuffer; no general UEFI storage or input stack |
| Touch | ✅ | Novatek NT36532E |
| Display | ⚠️ | Firmware GOP framebuffer handed off to `NativeLegacyDisplay`; the panel is not re-initialised and refresh is a work-loop timer |
| UFS | ⚠️ | XNU `NativeUfs` root read path and OS/SystemOS windows are verified; UEFI side has no general UFS access |
| Wi-Fi | ❌ | Kernel side builds when the inputs above are present; no firmware load or association has been qualified |
| Bluetooth | ❌ | |
| Camera | ❌ | |
| GPU | ⚠️ | Adreno 740 Metal through `NativeAdreno`; compositing works, but there is no panel-vblank hand-off or DCVS |
| USB | ⚠️ | fuxi `QcomXnuUsbDebug` debug backend; no general USB host/peripheral stack |
| Audio | ❌ | |
| Sensors | ❌ | |
| Battery driver | ❌ | |
| MiPPS | ❌ | |
| Suspend and resume | ❌ | |

✅ available, ⚠️ partial, ❌ not available.

## License

BSD-2-Clause-Patent. See [LICENSE](LICENSE).
