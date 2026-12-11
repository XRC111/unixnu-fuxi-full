#!/usr/bin/env python3
"""Apply the pinned shared GPU driver's Darwin23 source compatibility patch."""
from pathlib import Path
import re
import subprocess

root=Path(__file__).resolve().parents[1]
driver=root/'drivers/Adreno740'
revision=subprocess.check_output(['git','-C',driver,'rev-parse','HEAD'],text=True).strip()
# e8ef803: fuxi 2026-11-15 commit on a9a2cbb that already contains the compatibility patch (it then reverse-applies cleanly).
# f4a9fbb: fuxi 2026-11-18 merge of upstream 1c9029b, keeping the task-role compatibility (NativeAdrenoUserClient.cpp).
# 149ef6d8: what UniXNU's own gitlink pins for drivers/Adreno740. It predates the fuxi compatibility
# patches, so the forward apply below is the path that runs; a differing context still raises.
KNOWN = ('149ef6d8ac', 'a9a2cbb43b89', 'e8ef8031bdfd', 'f4a9fbb3da01')
if not any(revision.startswith(prefix) for prefix in KNOWN):
    raise SystemExit('Unexpected Adreno740 revision; requalify the compatibility patch')
# f4a9fbb carries every line of the patch (the merge kept fuxi's side); only an upstream comment beside it was reworded
# (sheng-gpu-wc -> gpu-wc), so the reverse check cannot match: accepted as applied.
if revision=='f4a9fbb3da01457a35a127e62be64ab702bd2c18':
    print('Darwin23 GPU compatibility already in the fuxi upstream merge'); raise SystemExit(0)
patch=root/'patches/drivers/adreno740-darwin23-task-role.patch'
def check(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(patch)],capture_output=True).returncode==0
if check('--reverse','--check'):
    print('Darwin23 GPU compatibility already applied')
elif check('--check'):
    subprocess.run(['git','-C',driver,'apply',str(patch)],check=True)
else:
    raise SystemExit('GPU source context differs; refusing partial patch application')
# The pinned fixture defines the allocator the driver's constructor uses but not the IOFree its destructor
# does, so the host simulation cannot compile NativeAdrenoSubmit.cpp: "use of undeclared identifier
# 'IOFree'". Only the host build compiles that pair - the kernel build uses the real IOKit - so only the
# host fixture needs the missing definition.
hostsim=root/'patches/drivers/adreno740-hostsim-iofree.patch'
def check_hostsim(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(hostsim)],capture_output=True).returncode==0
if check_hostsim('--reverse','--check'):
    print('host simulation IOFree already present')
elif check_hostsim('--check'):
    subprocess.run(['git','-C',driver,'apply',str(hostsim)],check=True)
else:
    raise SystemExit('host simulation fixture context differs; refusing partial patch application')
# The darwin23 patch above still carries the kernel-private <sys/resource_private.h> include: the real
# kernel build resolves it from the XNU SDK, but the host simulation (scripts/check-turnip-darwin-host.py)
# compiles this driver with the macOS SDK and only -I tests, where no such private header exists. That made
# NativeAdrenoUserClient.cpp fail with "fatal error: 'sys/resource_private.h' file not found" before the
# patch's own compatibility branches could run. Supply the GPU-role surface as an authored double under
# tests/sys/, which only the host build's -I tests can reach (the kernel build never sees it). It defines
# the two PRIO_DARWIN_GPU_* macros so the pinned patch selects its real-API branch, plus current_task and
# task_get_gpu_role stubs for that branch; self-contained so it does not depend on fixture include order.
resource_private=root/'patches/drivers/adreno740-hostsim-resource-private.patch'
def check_resource_private(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(resource_private)],capture_output=True).returncode==0
if check_resource_private('--reverse','--check'):
    print('host simulation resource_private header already present')
elif check_resource_private('--check'):
    subprocess.run(['git','-C',driver,'apply',str(resource_private)],check=True)
else:
    raise SystemExit('host simulation resource-private header context differs; refusing partial patch application')
# The host shim links NativeAdrenoSubmit/Ring/UserClient.o into libhostiokit.dylib, but the pinned
# check-turnip-darwin-host.py (a read-only unixnu script) compiles only nine core objects and leaves out
# NativeAdrenoPreempt.cpp and NativeAdrenoPublish.cpp. That made the link fail with eight undefined
# NativeAdrenoPreempt::* symbols and _native_adreno_now_us. Pull the self-contained Preempt translation unit
# into host_gpu_service.cpp (already in the shim's link, compiled with -I kit so the include resolves) and
# define native_adreno_now_us over the fixture's mach_absolute_time() double; the kernel build is unaffected
# (it compiles the real Preempt.cpp/Publish.cpp and never builds tests/hostsim).
preempt=root/'patches/drivers/adreno740-hostsim-preempt.patch'
def check_preempt(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(preempt)],capture_output=True).returncode==0
if check_preempt('--reverse','--check'):
    print('host simulation Preempt/now_us definitions already present')
elif check_preempt('--check'):
    subprocess.run(['git','-C',driver,'apply',str(preempt)],check=True)
else:
    raise SystemExit('host simulation host_gpu_service context differs; refusing partial patch application')
# With Preempt linked the host smoke runs for the first time and vkCreateDevice fails: Turnip seeds its client
# VA heap at the va_start GetDeviceInfo reports and maps the first BO (global_bo) at that address, but the
# fixture's kernel buffers now occupy GpuPreemptSmmuIova=0x20000000 (the old va_start), so preflight refuses
# the map as overlapping and Turnip reports VK_ERROR_OUT_OF_DEVICE_MEMORY. Report the driver's real per-process
# base GpuClientVaStart=0x100000000 instead: above every kernel buffer and still below the 48-bit aperture.
client_va=root/'patches/drivers/adreno740-hostsim-client-va.patch'
def check_client_va(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(client_va)],capture_output=True).returncode==0
if check_client_va('--reverse','--check'):
    print('host simulation client VA base already relocated')
elif check_client_va('--check'):
    subprocess.run(['git','-C',driver,'apply',str(client_va)],check=True)
else:
    raise SystemExit('host simulation client VA context differs; refusing partial patch application')
# The host smoke then runs, and check-turnip-darwin-host.py's watchdog check fails: it drives the same plugin_smoke
# with HOSTSIM_STALL=17 and requires exactly one sample naming marker 6004, but the plugin's watchdog samples on its
# 150th 100 ms iteration (NativeTurnipSmoke.h runWatched: checkpoints 15/45/90 s counted in 100 ms ticks, not in wall
# time). On a shared runner each tick overshoots - 150 x 118 ms is 17.7 s - so a 17 s stall of the first BoAlloc ends
# before the sample lands, the run finishes at "watchdog samples: 0", and the step dies with "The plugin watchdog did
# not sample the stalled worker as expected" and an empty watchdog log. The fixture is the only side that can widen the
# window (the check and the plugin are read-only pins), so the shim holds the worker across that checkpoint for twice
# the requested span - still far below the watchdog's second checkpoint (45 ticks), so exactly one sample is reported -
# and prints the admission and the stall so a later failure says which of the two was missing. Host only.
stall_window=root/'patches/drivers/adreno740-hostsim-stall-window.patch'
def check_stall_window(*args):
    return subprocess.run(['git','-C',driver,'apply',*args,str(stall_window)],capture_output=True).returncode==0
if check_stall_window('--reverse','--check'):
    print('host simulation watchdog stall window already widened')
elif check_stall_window('--check'):
    subprocess.run(['git','-C',driver,'apply',str(stall_window)],check=True)
else:
    raise SystemExit('host simulation IOKit shim context differs; refusing partial patch application')
