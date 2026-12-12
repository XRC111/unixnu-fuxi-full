// WCN7850 hw2.0 firmware, embedded as zlib streams and inflated on first use by fuxi_wifi_firmware_get
// (FuxiWifiFwStore.cpp): DarwinBoot refuses a kernel.macho over 128 MiB, which the plain files pushed it past.
// In __DATA, after the kernel's code: in __DATA,__const (before __TEXT_EXEC) they would move late objects out
// of the +/-128 MB branch range of the prelinked kexts.
//
// The .incbin targets used to be absolute paths under /home/xiaomi/sadnut-fuxi-local-20261103/wifi-firmware,
// the machine this port was developed on. build-native-legacy-display.py now rewrites the three names below
// into the directory FUXI_WIFI_FIRMWARE names and compiles that copy, so the same source builds in CI.
.section __DATA,__data
.p2align 4
.globl _fuxi_wifi_amss_z_start
_fuxi_wifi_amss_z_start:
.incbin "@AMSS_ZLIB@"
.globl _fuxi_wifi_amss_z_end
_fuxi_wifi_amss_z_end:
.p2align 4
.globl _fuxi_wifi_m3_z_start
_fuxi_wifi_m3_z_start:
.incbin "@M3_ZLIB@"
.globl _fuxi_wifi_m3_z_end
_fuxi_wifi_m3_z_end:
.p2align 4
.globl _fuxi_wifi_board2_z_start
_fuxi_wifi_board2_z_start:
.incbin "@BOARD2_ZLIB@"
.globl _fuxi_wifi_board2_z_end
_fuxi_wifi_board2_z_end:
.p2align 4
.globl _fuxi_wifi_board_z_start
_fuxi_wifi_board_z_start:
.incbin "@BOARD_ZLIB@"
.globl _fuxi_wifi_board_z_end
_fuxi_wifi_board_z_end:
