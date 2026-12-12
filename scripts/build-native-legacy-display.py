#!/usr/bin/env python3
"""Bind an owned concrete backend to the unchanged original Legacy lifecycle."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'build/native-legacy-display';OUT.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(ROOT/'kits/NativePrelink'))
from native_prelink import macho,backed_offset,exports
def run(cmd,**kw):return subprocess.check_output([str(x) for x in cmd],timeout=90,**kw)
def require(v,why):
    if not v:raise SystemExit(why)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
try:
    print(run(['python3',ROOT/'scripts/audit-mobile-graphics-legacy.py'],text=True),end='')
except subprocess.CalledProcessError as e:
    print('legacy display audit skipped (no prelink candidate yet):', e.output if hasattr(e,'output') else e)

# The audit above reports through SystemExit, so its message goes to stderr and the except above cannot see
# it. Whether the candidate exists is the question that decides, so ask it directly.
ABI = ROOT / 'build/display-analysis/mobile-graphics-legacy-abi.json'
if not ABI.is_file():
    # First pass from scratch: build_archives runs before the link that writes the prelinked candidate this
    # step reads, so emit an archive with the expected name. The kernel link needs the file to exist, and ar
    # refuses an archive with no members, so a tiny object with one harmless symbol is compiled into it. A
    # second pass, with the candidate present, replaces it with the real driver.
    import subprocess as _sub
    archive = OUT / 'libNativeLegacyDisplay.late.a'
    placeholder_c = OUT / 'placeholder.c'
    placeholder_o = OUT / 'placeholder.o'
    placeholder_c.write_text('void native_legacy_display_placeholder(void) {}\n')
    sdk = _sub.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
    _sub.run(['xcrun', 'clang', '-target', 'arm64-apple-ios17.0', '-isysroot', sdk,
              '-c', placeholder_c, '-o', placeholder_o], check=True)
    archive.unlink(missing_ok=True)
    _sub.run(['xcrun', 'ar', 'rcs', archive, placeholder_o], check=True)
    (OUT / 'build-report.json').write_text(json.dumps({
        'skipped': 'no prelinked candidate in this phase',
        'reason': 'build_archives runs before the link that produces one',
        'archive': archive.name,
        'archive_bytes': archive.stat().st_size,
        'second_pass_required': True,
        # build-xnu-4k-baseline.sh checks these two before linking, so the placeholder has to carry them
        # too: the archive hash must match its own bytes, and the source map can be empty because this pass
        # compiled none of the driver's sources.
        'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
        'source_sha256': {},
    }, indent=2) + '\n')
    print('build-native-legacy-display: no candidate yet, wrote an empty ' + archive.name)
    raise SystemExit(0)

audit=json.loads(ABI.read_text())
pure=audit['abstract_slots'];methods=audit['methods']
header='''// SPDX-License-Identifier: BSD-2-Clause-Patent
// Opaque ABI storage for the exact original class, not source-level access
// to its private fields. The actual original metadata supplies its full
// Framebuffer/Service/IOService ancestry. Only qualified base prototypes may
// be called from source; opaque entries are original dispatch targets only.
#pragma once
#include <IOKit/IOService.h>
#include <libkern/libkern.h>
struct OriginalLegacySwapRequest;
// Exact 21H461 request ABI consumed by the pinned GopFramebuffer source.
struct OriginalLegacyStateRequest {uint32_t skipRequested,requested,skipPowered,powered;uint8_t changed;uint8_t pad[11];};
static_assert(sizeof(OriginalLegacyStateRequest)==28,"Original state request extent");
static constexpr unsigned kRequestRect0=17,kRequestRect1=81,kRequestMasks=792,kRequestOptions=804,kRequestDims=816,kRequestSurfaces=2624;
class IOMobileFramebufferLegacy : public IOService {
 OSDeclareAbstractStructors(IOMobileFramebufferLegacy)
 unsigned char originalPrivate[0x18a0-sizeof(IOService)];
public:
 // Both fields are qualified by the complete original slot-249 getter.
 // This modifies this object's own mode state, never a vtable or executable.
 void installBootDimensions(uint32_t width,uint32_t height) {
  *reinterpret_cast<uint32_t *>(reinterpret_cast<unsigned char *>(this)+5808)=width;
  *reinterpret_cast<uint32_t *>(reinterpret_cast<unsigned char *>(this)+5812)=height;
 }
 const OriginalLegacySwapRequest *pendingSwapRequest() const {
  const OriginalLegacySwapRequest *request=nullptr;
  memcpy(&request,reinterpret_cast<const unsigned char *>(this)+5480,sizeof(request));return request;
 }
 // The real normal scanout backend removes its pending head before calling
 // slot 295. Slot 312 is a discard path (terminal state 8), not presentation.
 // The queue is a tail queue (head at +5480, tail pointer at +5488, each request's next at +2960 and previous-link at +2968): taking the head
 // moves the next request, if a client already queued one behind it (int-132: swap 3 arrived during swap 2's GPU copy and the old
 // single-entry form refused to retire swap 2, so every wait on it stayed busy), up to the head. The original queue's reference
 // moves to the current-swap slot for the original completion body.
 bool activateOnlyPendingSwap(const OriginalLegacySwapRequest *request) {
  auto self=reinterpret_cast<unsigned char *>(this);
  auto bytes=reinterpret_cast<const unsigned char *>(request);
  const void *current=nullptr,*head=nullptr,*tail=nullptr,*next=nullptr,*previous=nullptr;
  memcpy(&current,self+5472,8);memcpy(&head,self+5480,8);memcpy(&tail,self+5488,8);
  if(!request || current || head!=request)return false;
  memcpy(&next,bytes+2960,8);memcpy(&previous,bytes+2968,8);
  if(previous!=self+5480)return false;
  if(next) {
   const void *link=self+5480;
   memcpy(const_cast<unsigned char *>(reinterpret_cast<const unsigned char *>(next))+2968,&link,8);
  } else if(tail!=bytes+2960)return false;
  memcpy(self+5472,&request,8);
  if(next) {memcpy(self+5480,&next,8);}
  else {const void *empty=nullptr,*emptyTail=self+5480;memcpy(self+5480,&empty,8);memcpy(self+5488,&emptyTail,8);}
  return true;
 }
 void free() override;
 bool init(OSDictionary *properties=nullptr) override;
 IOReturn setProperties(OSObject *) override;
 void systemWillShutdown(IOOptionBits) override;
 IOService *probe(IOService *,SInt32 *) override;
 bool start(IOService *) override;
 void stop(IOService *) override;
 IOWorkLoop *getWorkLoop() const override;
 IOReturn newUserClient(task_t,void *,UInt32,IOUserClient **) override;
 IOReturn setPowerState(unsigned long,IOService *) override;
'''
for i in range(168,358):
    if i==184:header+=' virtual bool isMainDisplay();\n'
    elif i==188:header+=' virtual IOReturn getDotPitch(uint32_t *);\n'
    elif i==213:header+=' virtual IOReturn supportedFrameInfo(uint32_t,uint32_t *,char *,uint32_t *)=0;\n'
    elif i==249:header+=' virtual void getDisplayDimensions(uint32_t *,uint32_t *);\n'
    elif i==290:header+=' virtual void kickSwapQueue();\n'
    elif i==296:header+=' virtual bool validateSwap(const OriginalLegacySwapRequest *);\n'
    elif i==295:header+=' virtual void completeCurrentSwap();\n'
    elif i==337:header+=' virtual IOReturn collectCompletionReports(uint32_t,void *,uint32_t *,uint32_t)=0;\n'
    elif i==288:header+=' virtual bool startHardware();\n'
    elif i==354:header+=' virtual int applyStateRequest(OriginalLegacyStateRequest *,bool);\n'
    elif i==301:header+=' virtual bool getRefreshAttributes(uint64_t *,bool);\n'
    elif i in pure:header+=f' virtual __attribute__((noreturn)) void opaque{i}()=0;\n'
    else:header+=f' virtual __attribute__((deprecated("Unclassified ABI: never call from source"))) void opaque{i}();\n'
header+='};\nstatic_assert(sizeof(IOMobileFramebufferLegacy)==0x18a0,"Actual original instance extent");\n'
leaves = [i for i in pure if i not in (213,337)]
require(len(leaves)==7 and all(168<=i<358 for i in leaves), 'Expected seven guarded Legacy leaves')
header += '#define NATIVE_LEGACY_LEAVES(X) ' + ' '.join(f'X({i})' for i in leaves) + '\n'
header += 'static constexpr unsigned kLegacyVsyncClients = 5592;\n'
(OUT/'OriginalLegacyFramebufferABI.h').write_text(header)
print(run(['python3',ROOT/'scripts/build-arm-driver.py','NativeLegacyDisplay'],text=True),end='')
obj=OUT/'NativeLegacyDisplay.o';raw=obj.read_bytes();image=macho(raw)
st=next(p for c,p,_ in image['commands'] if c==2);sy,count,strings,_=struct.unpack_from('<4I',raw,st+8);symbols=[]
for i in range(count):
    ix,kind,section,_,va=struct.unpack_from('<IBBHQ',raw,sy+i*16)
    symbols.append((raw[strings+ix:raw.index(b'\0',strings+ix)].decode(),va,kind))
vtable=next(va for name,va,_ in symbols if name=='__ZTV19NativeLegacyDisplay');relocations={}
for segment in image['segments']:
    for sec in segment['sections']:
        if sec['va']<=vtable<sec['va']+sec['size']:
            ro,rc=struct.unpack_from('<2I',raw,sec['command_offset']+56)
            for i in range(rc):
                offset,bits=struct.unpack_from('<2I',raw,ro+i*8)
                if bits>>27&1 and bits>>28==0 and bits>>25&3==3:relocations[sec['va']+offset]=symbols[bits&0xffffff][0]
compiled=[relocations.get(vtable+16+i*8) for i in range(358)]
require(all(compiled) and vtable+16+358*8 not in relocations,'Exact owned 358-entry vtable')
# The prelink this build runs writes its candidate next to the kernel it produced, at <out>/fuxi/kernel, and
# the tree is <out>/fuxi/tree. That is the artifact to bind against. The build/native-prelink names below are
# what earlier device repositories staged by hand: nothing in this tree writes them, so they are only
# consulted after the real output, and only for a tree that was seeded with one.
candidate=ROOT.parent/'kernel'/'kernel.macho'
if not candidate.exists():  # pruned: same fallback as scripts/audit-mobile-graphics-legacy.py (identical original family executable)
    later=sorted((ROOT/'build/native-prelink').glob('native-owner-ufs-cpu-desktop-*-candidate.macho'),key=lambda f:f.stat().st_mtime)
    require(later,'No reference candidate available');candidate=later[-1]
old=candidate.read_bytes();old_image=macho(old)
names={n:v for v,group in exports(old,old_image).items() for n in group}
def read(va,n):
    at=backed_offset(old_image['segments'],va,n,len(old));return old[at:at+n]
bindings={'__ZN25IOMobileFramebufferLegacyC2EPK11OSMetaClass':0xfffffff0057865cc,
          '__ZN25IOMobileFramebufferLegacyD2Ev':0xfffffff005786618,
          '__ZN25IOMobileFramebufferLegacy10gMetaClassE':0xfffffff006b35940,
          '__ZTV25IOMobileFramebufferLegacy':int(audit['legacy_vptr'],16)-16}
owned=[];native=[]
for i,name in enumerate(compiled):
    expected=int(methods[i]['address'],16)
    if name.startswith(('__ZN19NativeLegacyDisplay','__ZNK19NativeLegacyDisplay')):
        owned.append(i);require(i in (0,1,7,14,84,86,87,141,155,184,188,288,290,296,301) or i in pure,'Only qualified own methods and guarded leaves override')
    elif '25IOMobileFramebufferLegacy' in name:
        require(i not in pure,'No unresolved original abstract backend target');bindings[name]=expected
    else:
        require(i<168 and names.get(name)==expected,'Actual inherited native base symbol '+str(i));native.append(i)
require(owned==sorted([0,1,7,14,84,86,87,141,155,184,188,288,290,296,301]+pure),'Exact owned method set')
undefined={n for n,_,k in symbols if k==1 and 'IOMobileFramebufferLegacy' in n}
require(undefined==set(bindings),'All and only actual original-class imports qualified')
# Exact original IOSurface getters, independently observed through the real
# original swap request. These aliases call original code; no object layout
# is substituted and no original method/vtable is patched.
for name,address,field,wide in [
    ('descriptor',0xfffffff004b9ead0,48,True),('width',0xfffffff004b9ebbc,88,True),
    ('height',0xfffffff004b9ebc4,96,True),('stride',0xfffffff004b9ebd4,104,True),
    ('allocation',0xfffffff004b9ebfc,144,True),('format',0xfffffff004b9ebac,128,False),
    ('planes',0xfffffff004b9ebf4,152,False)]:
    expected=(0xf9400000 if wide else 0xb9400000)|((field//(8 if wide else 4))<<10)
    require(read(address,8)==struct.pack('<2I',expected,0xd65f03c0),'Exact original surface getter '+name)
    bindings['_native_legacy_surface_'+name]=address
# The original display-refresh notification sender (self, timestamp, continuous host time, frame interval): it sends the six-word
# vsync message (type 5) to every client entry queued at +5592, the tail queue that selector 72's registration (slot 208) fills at
# +5512 + type*16. The platform subclass that normally calls it on each panel vblank is not part of this port.
require(read(0xfffffff005796720,16)==bytes.fromhex('ff0302d1fd7b07a9fdc30191a0831ff8') and
        read(0xfffffff005796830,4)==bytes.fromhex('08ed4af9') and
        read(0xfffffff00579685c,16)==bytes.fromhex('e2230091c3008052240080521684ff97') and
        read(0xfffffff005795fbc,4)==bytes.fromhex('0ab182d2'),
        'Original vsync sender, its +5592 queue and six-word drop-allowed async send')
bindings['_native_legacy_vsync_notify']=0xfffffff005796720
# Slot 301 fills the six refresh words that setDisplayRefreshProperties publishes as IOMFBDisplayRefresh (minimum interval, its mach
# time, maximum interval, its mach time, step, its mach time; intervals in 32.32 seconds): the generic body fixes the minimum at
# 0x04444444 (1/60 s), and the render server paces its display timer by it.
require(int(methods[301]['address'],16)==0xfffffff00579ea5c and read(0xfffffff00579ea68,8)==bytes.fromhex('888888d28888a0f2') and
        read(0xfffffff00579ec54,4)==bytes.fromhex('08b544f9'),
        'Original slot-301 refresh words with the 1/60 s minimum, called by setDisplayRefreshProperties')
# setDisplayRefreshProperties itself (self): fills the six words through slot 301 and publishes them as IOMFBDisplayRefresh. Nothing in
# the family calls it (the platform subclass does), so without it the render server falls back to its own 1/60 s heartbeat.
require(read(0xfffffff00579ebb8,16)==bytes.fromhex('ff0302d1fd7b07a9fdc30191a0031ff8') and
        read(0xfffffff00579ed54,16)==bytes.fromhex('086540f90173ff90218c0c9100013fd6'),
        'Original setDisplayRefreshProperties publishing IOMFBDisplayRefresh through setProperty')
bindings['_native_legacy_set_refresh_properties']=0xfffffff00579ebb8
# Both protected destructors/constructors must follow the exact original chain.
def branch(pc):
    word=struct.unpack('<I',read(pc,4))[0];require(word&0xfc000000==0x94000000,'Actual protected base call')
    value=word&0x3ffffff;return pc+4*(value-(1<<26) if value&(1<<25) else value)
require(branch(0xfffffff0057865fc)==0xfffffff00577b510 and branch(0xfffffff005786630)==0xfffffff00577b55c,
        'Original protected Legacy C2/D2 really call their original Service bases')
# Actual caller passes only self at slot 288 and tests bit zero of w0.
require(read(0xfffffff005787ef8,16)==bytes.fromhex('080040f9088144f900013fd6e0000037'),
        'Original bool start_hardware() call and result check')
getter=int(methods[249]['address'],16)
for offset,field in [(0x30,5808),(0x58,5812)]:
    require(struct.unpack('<I',read(getter+offset,4))[0]==0xb9400000|((field//4)<<10)|(8<<5)|8,
            'Actual original width/height getter fields')
require(int(methods[295]['address'],16)==0xfffffff005795b88 and
        read(0xfffffff005795b98,16)==bytes.fromhex('e00740f9280080520101001272d3ff97'),
        'Actual original slot-295 passes true to the normal current completion body')
require(read(0xfffffff00578aa7c,24)==bytes.fromhex('080040f9084545f9030080d2e20303aa0400805200013fd6'),
        'Original completion calls optional report slot 337 with null outputs and zero limit')
require(read(0xfffffff005777e9c,16)==bytes.fromhex('080040f908e142f900013fd6c0000036'),
        'Original isMainDisplay dispatch uses only self and tests boolean bit zero')
asm=OUT/'original-bindings.S';asm.write_text(''.join(f'.globl {name}\n.set {name}, {va:#x}\n' for name,va in sorted(bindings.items())))
sdk=run(['xcrun','--sdk','iphoneos','--show-sdk-path'],text=True).strip()
run(['xcrun','clang','-target','arm64-apple-ios17.0','-isysroot',sdk,'-c',asm,'-o',OUT/'original-bindings.o'])
llvm=Path(run(['brew','--prefix','llvm'],text=True).strip())/'bin';late=OUT/'NativeLegacyDisplay.late.o'
run([llvm/'llvm-objcopy','--remove-section=__DATA,__mod_init_func','--globalize-symbol=__GLOBAL__sub_I_NativeLegacyDisplay.cpp',obj,late])
def code(data,info):
    sec=next(s for g in info['segments'] for s in g['sections'] if s['name']=='__text');return data[sec['fileoff']:sec['fileoff']+sec['size']]
require(code(raw,image)==code(late.read_bytes(),macho(late.read_bytes())),'Only owned initializer section registration changes')
r=json.loads((ROOT/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json').read_text().strip().rstrip(','))
cmd=[];args=r['arguments'];i=0;source=ROOT/'kits/sheng/LegacyDisplayProbe.cpp'
while i<len(args):
    value=args[i]
    if value==r['file']:cmd.append(str(source))
    elif value=='-o':cmd+=['-o',str(OUT/'LegacyDisplayProbe.o')];i+=1
    elif value=='-Xclang' and args[i+1].startswith('-W'):i+=1
    elif not value.startswith('-W'):cmd.append(value)
    i+=1
cmd+=['-Wall','-Wextra','-Werror','-Wno-unused-parameter','-Wno-unnecessary-virtual-specifier','-Wno-c99-designator','-Wno-reorder-init-list',
      # -Wunused-but-set-global is the Linux clang's, not Apple clang's; the same pair as
      # build-adreno-metal-plugin.py and build-fuxi-audio-hal.py use, otherwise -Werror makes the unknown
      # option itself the error.
      '-Wno-unknown-warning-option','-Wno-unused-but-set-global',
      '-Wno-deprecated-enum-enum-conversion','-Wno-missing-designated-field-initializers',
      '-I',str(ROOT/'.cache/xnu-work/osfmk')]
run(cmd,cwd=r['directory'])
hid_source=ROOT/'kits/sheng/HidInputProbe.cpp'
hid_obj=OUT/'HidInputProbe.o'
hid_cmd=[str(hid_source) if str(arg)==str(source) else str(hid_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd]
run(hid_cmd,cwd=r['directory'])
keystore_source=ROOT/'kits/sheng/KeyStoreProbe.cpp'
keystore_obj=OUT/'KeyStoreProbe.o'
keystore_cmd=[str(keystore_source) if str(arg)==str(source) else str(keystore_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd]
run(keystore_cmd,cwd=r['directory'])
process_source=ROOT/'kits/sheng/BootProcessProbe.c'
process_obj=OUT/'BootProcessProbe.o'
pr=json.loads((ROOT/'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json').read_text().strip().rstrip(','))
process_cmd=[];pa=pr['arguments'];j=0
while j<len(pa):
    value=pa[j]
    if value==pr['file']:process_cmd.append(str(process_source))
    elif value in ('-o','-MF','-MT','-MJ'):
        if value=='-o':process_cmd+=['-o',str(process_obj)]
        j+=1
    elif value=='-Xclang' and pa[j+1].startswith('-W'):j+=1
    elif not value.startswith('-W'):process_cmd.append(value)
    j+=1
process_cmd+=['-Wall','-Wextra','-Werror','-mgeneral-regs-only','-I',str(ROOT/'.cache/xnu-work/osfmk')]
run(process_cmd,cwd=pr['directory'])
trace_source=ROOT/'kits/sheng/BootUiTraceProbe.c'
trace_obj=OUT/'BootUiTraceProbe.o'
trace_cmd=[str(trace_source) if arg==str(process_source) else str(trace_obj) if arg==str(process_obj) else arg for arg in process_cmd]
run(trace_cmd,cwd=pr['directory'])
# UFS diagnostic log writer (sheng-log=1) and the guarded fastboot reset (sheng-autoreset=<seconds>).
log_source=ROOT/'kits/sheng/BootLog.c'
log_obj=OUT/'BootLog.o'
run([str(log_source) if arg==str(process_source) else str(log_obj) if arg==str(process_obj) else arg for arg in process_cmd]+['-I',str(ROOT/'kits/sheng')],cwd=pr['directory'])
reset_source=ROOT/'kits/sheng/BootReset.c'
reset_obj=OUT/'BootReset.o'
run([str(reset_source) if arg==str(process_source) else str(reset_obj) if arg==str(process_obj) else arg for arg in process_cmd]+['-I',str(ROOT/'kits/sheng')],cwd=pr['directory'])
# Default-off touch bring-up: C++ board probe plus the generic GENI SPI and Novatek protocol/touch libraries, compiled with the
# kernel C flags, and the firmware object generated from the copy kept outside Git.
cmd+=['-I',str(ROOT/'kits/sheng'),'-I',str(ROOT/'drivers/NativeGeniSpi'),'-I',str(ROOT/'drivers/NativeNovatekTouch')]
touch_dir=OUT/'touch';touch_dir.mkdir(exist_ok=True)
cpufreq_cpp=ROOT/'kits/sheng/CpuFreqProbe.cpp';cpufreq_obj=touch_dir/'CpuFreqProbe.o'
buttons_cpp=ROOT/'kits/sheng/FuxiButtons.cpp';buttons_obj=touch_dir/'FuxiButtons.o'
gpupower_cpp=ROOT/'kits/sheng/GpuPowerProbe.cpp';gpupower_obj=touch_dir/'GpuPowerProbe.o'
backlight_cpp=ROOT/'kits/sheng/BacklightProbe.cpp';backlight_obj=touch_dir/'BacklightProbe.o'
dpu_cpp=ROOT/'kits/sheng/DisplayTimingProbe.cpp';dpu_obj=touch_dir/'DisplayTimingProbe.o'
backlight_class_cpp=ROOT/'kits/sheng/AppleARMBacklight.cpp';backlight_class_obj=touch_dir/'AppleARMBacklight.o'
backlight_class_late=touch_dir/'AppleARMBacklight.late.o'
backlight_c=[ROOT/'kits/sheng/GeniI2c.c']
run([str(backlight_cpp) if str(arg)==str(source) else str(backlight_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
run([str(dpu_cpp) if str(arg)==str(source) else str(dpu_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
run([str(backlight_class_cpp) if str(arg)==str(source) else str(backlight_class_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
dpu_stub_source=ROOT/'kits/sheng/FuxiDpuScanoutStubs.c'
dpu_stub_obj=OUT/'FuxiDpuScanoutStubs.o'
run([str(dpu_stub_source) if arg==str(process_source) else str(dpu_stub_obj) if arg==str(process_obj) else arg for arg in process_cmd],cwd=pr['directory'])
fence_stub_source=ROOT/'kits/sheng/BootLogFenceStubs.c'
fence_stub_obj=OUT/'BootLogFenceStubs.o'
run([str(fence_stub_source) if arg==str(process_source) else str(fence_stub_obj) if arg==str(process_obj) else arg for arg in process_cmd],cwd=pr['directory'])
# The staged AGXAccelerator (drivers/NativeAdreno/NativeAdrenoAccelerator.cpp) is not in this build's archive
# list. GpuPowerProbe.cpp declares its three entry points weak and publishMetal() refuses to go on unless all
# three are non-null; FuxiButtons.cpp calls the sampler only when it is. ld64 still requires every reference to
# be defined in a static Mach-O, so these zero-valued definitions stand in - the same rule the stage-A stubs
# follow. instance_size() returns 0, not the 136 the original IOAcceleratorES class has, so publishMetal stops
# at its own size check instead of building an accelerator that does not exist. Delete these when the
# accelerator joins the archive list; they are the only definitions of these four names in the link then.
gpu_accel_stub_source=OUT/'GpuAcceleratorStubs.c';gpu_accel_stub_obj=OUT/'GpuAcceleratorStubs.o'
# The asm label is the complete symbol name, so it carries both underscores; a single one would define
# _GLOBAL__sub_I_... and leave __GLOBAL__sub_I_... undefined, which is the name ld64 reports.
gpu_accel_stub_source.write_text(
    'void native_adreno_accelerator_static_init(void) __asm__("__GLOBAL__sub_I_NativeAdrenoAccelerator.cpp");\n'
    'void native_adreno_accelerator_static_init(void) {}\n'
    'void *native_adreno_accelerator_allocate(void) { return 0; }\n'
    'unsigned native_adreno_accelerator_instance_size(void) { return 0; }\n'
    'void unixnu_sample_task(const char *name) { (void)name; }\n')
run([str(gpu_accel_stub_source) if arg==str(process_source) else str(gpu_accel_stub_obj) if arg==str(process_obj) else arg for arg in process_cmd],cwd=pr['directory'])
run([str(gpupower_cpp) if str(arg)==str(source) else str(gpupower_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd]+['-I',str(ROOT/'drivers/Adreno740'),'-I',str(ROOT/'kits/ArmSmmu4K'),'-I',str(ROOT/'kits/AdrenoFirmware'),'-I',str(ROOT/'kits/AdrenoPM4')],cwd=r['directory'])
run([str(cpufreq_cpp) if str(arg)==str(source) else str(cpufreq_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
run([str(buttons_cpp) if str(arg)==str(source) else str(buttons_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
# The WiFi module (Ath12kWifi), as UniXNU-sheng's display build adds it: the board code includes its interface header, and the objects the
# module's builder prints (every global but the nw_wifi_* entry points renamed _nwk*) join the archive. One runtime per kernel (both define
# the nw_wifi_* entry points), chosen by FUXI_WIFI_RUNTIME:
#   legacy (default): Ath12kWifi f6bf561, its in-kernel station and WPA2, with FuxiWifiNw21.cpp and FuxiWifiNet.cpp (en0, Apple80211), as
#                     sheng ran it on iPadOS 17.7.11 21H461 at a57341b; built by scripts/build-native-wifi.py (sheng a57341b)
#   mainline:         Ath12kWifi 28de7b9, cfg80211/mac80211 and a userspace supplicant, with FuxiWifiNw.cpp; scripts/build-ath12k-wifi.py
#
# Two of the module's inputs are not part of this repository: deps/linux is a full kernel source tree the
# layout step links the driver sources out of, and the WCN7850 firmware sits in a directory outside the
# checkout. A tree without them cannot build any of the module - the driver objects, the in-kernel station
# that calls into them and the embedded firmware are one unit - so it builds none of it. The two probe entry
# points LegacyDisplayProbe.cpp calls are still needed, because this archive is force-loaded and every name it
# imports has to resolve; they get zero-valued definitions, which is the same rule the stage-A stubs follow.
# The subsystem is absent and says so rather than pretending to be present.
#
# The three firmware files have to come from this device. linux-firmware's ath12k/WCN7850/hw2.0 is not a
# substitute: board-2.bin carries the board's own calibration data, so another board's copy links, boots and
# then never associates. Any stand-in that only makes the build pass is worse than no Wi-Fi at all, because
# the result is flashed before anyone finds out.
import os
wifi_runtime=os.environ.get('FUXI_WIFI_RUNTIME','legacy')
require(wifi_runtime in ('legacy','mainline'),'FUXI_WIFI_RUNTIME is legacy or mainline')
device_dir=(ROOT/'kits/sheng').resolve().parent
nativewifi=device_dir/('drivers/Ath12kWifiLegacy' if wifi_runtime=='legacy' else 'drivers/Ath12kWifi')
require((nativewifi/'include/nw_abi.h').exists(),'Ath12kWifi module directory '+str(nativewifi))
fwdir=Path(os.environ.get('FUXI_WIFI_FIRMWARE','/home/xiaomi/sadnut-fuxi-local-20261103/wifi-firmware'))
wifi_buildable=(nativewifi/'deps/linux').is_dir() and (fwdir/'manifest.json').is_file()
# FuxiWifiMhi.cpp and FuxiWifiFwStore.cpp include FuxiWifiFirmwareSizes.h, so it has to exist before the
# compile below. Its four values come from the same manifest the packer verifies, so a reader cannot
# disagree with the file that was packed; they were literals in three sources.
if wifi_buildable:
    run(['python3',str(ROOT/'scripts/make-wifi-fw-header.py'),str(fwdir),str(ROOT/'kits/sheng/FuxiWifiFirmwareSizes.h')])
wifi_objs=[];wifi_sources=[]
if not wifi_buildable:
    wifi_stub_source=OUT/'FuxiWifiStubs.c';wifi_stub_obj=OUT/'FuxiWifiStubs.o'
    wifi_stub_source.write_text('void fuxi_wifi_probe(void) {}\nvoid fuxi_wifi_link_probe(void) {}\n')
    run([str(wifi_stub_source) if str(arg)==str(process_source) else str(wifi_stub_obj) if str(arg)==str(process_obj) else arg for arg in process_cmd],cwd=pr['directory'])
    wifi_objs=[wifi_stub_obj]
    # Name the input that is actually absent, not both: a run that has the sources and no firmware should not
    # send anyone looking at deps/linux.
    wifi_missing=[str(p) for p,ok in ((nativewifi/'deps/linux',(nativewifi/'deps/linux').is_dir()),
                                      (fwdir/'manifest.json',(fwdir/'manifest.json').is_file())) if not ok]
    print('wifi runtime: '+wifi_runtime+' not built; missing '+', '.join(wifi_missing))
else:
    wifi_cpp=ROOT/'kits/sheng/FuxiWifiProbe.cpp';wifi_obj=touch_dir/'FuxiWifiProbe.o'
    run([str(wifi_cpp) if str(arg)==str(source) else str(wifi_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
    wifilink_cpp=ROOT/'kits/sheng/FuxiWifiLink.cpp';wifilink_obj=touch_dir/'FuxiWifiLink.o'
    run([str(wifilink_cpp) if str(arg)==str(source) else str(wifilink_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd],cwd=r['directory'])
    wifimhi_cpp=ROOT/'kits/sheng/FuxiWifiMhi.cpp';wifimhi_obj=touch_dir/'FuxiWifiMhi.o'
    run([str(wifimhi_cpp) if str(arg)==str(source) else str(wifimhi_obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd]+['-I',str(ROOT/'kits/ArmSmmu4K')],cwd=r['directory'])
    def wifi_compile(cpp,obj):
        run([str(cpp) if str(arg)==str(source) else str(obj) if str(arg)==str(OUT/'LegacyDisplayProbe.o') else arg for arg in cmd]+['-I',str(nativewifi/'include')],cwd=r['directory'])
    wifinw_cpp=ROOT/'kits/sheng'/('FuxiWifiNw21.cpp' if wifi_runtime=='legacy' else 'FuxiWifiNw.cpp');wifinw_obj=touch_dir/'FuxiWifiNw.o'
    wifi_compile(wifinw_cpp,wifinw_obj)
    wifistore_cpp=ROOT/'kits/sheng/FuxiWifiFwStore.cpp';wifistore_obj=touch_dir/'FuxiWifiFwStore.o'
    wifi_compile(wifistore_cpp,wifistore_obj)
    wifi_board_objs=[wifinw_obj,wifistore_obj];wifi_board_sources=[wifinw_cpp,wifistore_cpp]
    if wifi_runtime=='legacy':
        # The network side's metaclasses are registered late (FuxiWifiNw21.cpp netStart): its static initializer leaves __mod_init_func.
        wifinet_cpp=ROOT/'kits/sheng/FuxiWifiNet.cpp';wifinet_obj=touch_dir/'FuxiWifiNet.o';wifinet_late=touch_dir/'FuxiWifiNet.late.o'
        wifi_compile(wifinet_cpp,wifinet_obj)
        run([llvm/'llvm-objcopy','--remove-section=__DATA,__mod_init_func','--globalize-symbol=__GLOBAL__sub_I_FuxiWifiNet.cpp',wifinet_obj,wifinet_late])
        wifi_board_objs.append(wifinet_late);wifi_board_sources.append(wifinet_cpp)
        wifi_module_objs=[Path(l.split(' ',1)[1]) for l in subprocess.check_output(['python3',str(ROOT/'scripts/build-native-wifi.py'),str(nativewifi),str(touch_dir/'ath12k-wifi-legacy')],text=True,timeout=900).splitlines() if l.startswith('OBJ ')]
        require(len(wifi_module_objs)>=50,'Ath12kWifi f6bf561 objects')
    else:
        wifi_module_objs=[Path(l.split(' ',1)[1]) for l in subprocess.check_output(['python3',str(ROOT/'scripts/build-ath12k-wifi.py'),str(nativewifi),str(touch_dir/'ath12k-wifi')],text=True,timeout=900).splitlines() if l.startswith('OBJ ')]
        require(len(wifi_module_objs)>100,'Ath12kWifi objects')
    print('wifi runtime: '+wifi_runtime+' module '+str(nativewifi)+' objects '+str(len(wifi_module_objs)))
    mhi_obj=touch_dir/'MhiBoot.o'
    run([str(ROOT/'kits/sheng/MhiBoot.c') if str(arg)==str(process_source) else str(mhi_obj) if str(arg)==str(process_obj) else arg for arg in process_cmd]+['-I',str(ROOT/'kits/sheng')],cwd=pr['directory'])
    # The WCN7850 files (wifi-firmware/manifest.json) go into the kernel as zlib streams: DarwinBoot loads no kernel.macho over 128 MiB.
    import zlib
    for name,want in json.loads((fwdir/'manifest.json').read_text())['files'].items():
        raw=(fwdir/name).read_bytes()
        require(hashlib.sha256(raw).hexdigest()==want['sha256'] and len(raw)==want['bytes'],'WCN7850 firmware '+name)
        packed=zlib.compress(raw,9)
        require(zlib.decompress(packed)==raw,'zlib round trip '+name)
        target=fwdir/(name+'.zlib')
        if not target.exists() or target.read_bytes()!=packed:target.write_bytes(packed)
    # FuxiWifiFirmware.S named its three .incbin targets with absolute paths under the machine this port was
    # written on, so it could not assemble anywhere else. The template's three placeholders are replaced here
    # with the .zlib files just written and the result compiled in place of the committed source.
    fw_obj=touch_dir/'FuxiWifiFirmware.o'
    fw_asm=touch_dir/'FuxiWifiFirmware.S'
    fw_asm.write_text((ROOT/'kits/sheng/FuxiWifiFirmware.S').read_text()
                      .replace('@AMSS_ZLIB@',str(fwdir/'amss.bin.zlib'))
                      .replace('@M3_ZLIB@',str(fwdir/'m3.bin.zlib'))
                      .replace('@BOARD2_ZLIB@',str(fwdir/'board-2.bin.zlib'))
                      .replace('@BOARD_ZLIB@',str(fwdir/'board.bin.zlib')))
    run(['xcrun','clang','-target','arm64-apple-ios17.0','-c',str(fw_asm),'-o',str(fw_obj)])
    wifi_objs=[wifi_obj,wifilink_obj,wifimhi_obj,*wifi_board_objs,*wifi_module_objs,mhi_obj,fw_obj]
    wifi_sources=[wifi_cpp,wifilink_cpp,wifimhi_cpp,*wifi_board_sources,
                  ROOT/'kits/sheng/FuxiWifiClock.h',ROOT/'kits/sheng/MhiBoot.c',ROOT/'kits/sheng/FuxiWifiFirmware.S',
                  ROOT/'kits/sheng/FuxiWifiFirmwareSizes.h']
touch_c=[ROOT/'drivers/NativeGeniSpi/GeniSpi.c']
touch_objs=[]
for src in touch_c+backlight_c:
    obj=touch_dir/(src.stem+'.o');touch_objs.append(obj)
    run([str(src) if arg==str(process_source) else str(obj) if arg==str(process_obj) else arg for arg in process_cmd],cwd=pr['directory'])
run([llvm/'llvm-objcopy','--remove-section=__DATA,__mod_init_func','--globalize-symbol=__GLOBAL__sub_I_AppleARMBacklight.cpp',
     backlight_class_obj,backlight_class_late])
archive=OUT/'libNativeLegacyDisplay.late.a';archive.unlink(missing_ok=True)
print(run(['python3',ROOT/'scripts/build-native-hid-input.py'],text=True),end='')
hid_dir=ROOT/'build/native-hid-input'
print(run(['python3',ROOT/'scripts/build-arm-driver.py','NativeKeyStoreEvents'],text=True),end='')
keyevents=ROOT/'build/native-keystore-events'
keyevents_late=keyevents/'NativeKeyStoreEvents.late.o'
run([llvm/'llvm-objcopy','--remove-section=__DATA,__mod_init_func',
     '--globalize-symbol=__GLOBAL__sub_I_NativeKeyStoreEvents.cpp',
     keyevents/'NativeKeyStoreEvents.o',keyevents_late])
require(code((keyevents/'NativeKeyStoreEvents.o').read_bytes(),macho((keyevents/'NativeKeyStoreEvents.o').read_bytes()))==
        code(keyevents_late.read_bytes(),macho(keyevents_late.read_bytes())),'Owned event-service instructions unchanged by late init staging')
run(['xcrun','ar','rcs',archive,late,OUT/'original-bindings.o',OUT/'LegacyDisplayProbe.o',hid_obj,keystore_obj,process_obj,trace_obj,log_obj,reset_obj,
     hid_dir/'NativeHidInput.late.o',hid_dir/'hid-original-bindings.o',keyevents_late,cpufreq_obj,gpupower_obj,
     buttons_obj,*wifi_objs,backlight_obj,dpu_obj,backlight_class_late,dpu_stub_obj,fence_stub_obj,gpu_accel_stub_obj,*touch_objs])
sources=[ROOT/'drivers/GopFramebuffer/NativeLegacyDisplay.cpp',
         ROOT/'drivers/GopFramebuffer/NativeLegacyRequest.h',source,hid_source,keystore_source,process_source,trace_source,log_source,reset_source,ROOT/'kits/sheng/BootResetCore.h',ROOT/'kits/sheng/BootUiTraceCore.h',ROOT/'kits/sheng/BootUiTraceDetails.h',
         ROOT/'drivers/NativeHidInput/NativeHidInput.cpp',ROOT/'scripts/build-native-hid-input.py',
         ROOT/'drivers/NativeKeyStoreEvents/NativeKeyStoreEvents.cpp',cpufreq_cpp,buttons_cpp,*wifi_sources,backlight_cpp,dpu_cpp,backlight_class_cpp,*backlight_c,
         ROOT/'kits/sheng/GeniI2c.h',ROOT/'kits/sheng/TouchBoard.h',
         ROOT/'drivers/NativeGeniSpi/GeniSpi.c',ROOT/'drivers/NativeGeniSpi/GeniSpi.h',dpu_stub_source,fence_stub_source,gpu_accel_stub_source]
print(run(['python3',ROOT/'scripts/build-arm-driver.py','NativeGOPPresenter'],text=True),end='')
gop=ROOT/'build/native-gop-presenter';gop_late=gop/'NativeGOPPresenter.late.o'
run([llvm/'llvm-objcopy','--remove-section=__DATA,__mod_init_func','--globalize-symbol=__GLOBAL__sub_I_NativeGOPPresenter.cpp',
     gop/'NativeGOPPresenter.o',gop_late])
require(code((gop/'NativeGOPPresenter.o').read_bytes(),macho((gop/'NativeGOPPresenter.o').read_bytes()))==
        code(gop_late.read_bytes(),macho(gop_late.read_bytes())),'Owned presenter instructions unchanged by late init staging')
run(['xcrun','ar','rcs',archive,gop_late])
sources.extend([ROOT/'drivers/GopFramebuffer/NativeGOPPresenter.cpp',ROOT/'drivers/GopFramebuffer/NativeGOPWire.h'])
(OUT/'build-report.json').write_text(json.dumps(dict(
    source_sha256={str(p.relative_to(ROOT)):sha(p) for p in sources},generated_abi_sha256=sha(OUT/'OriginalLegacyFramebufferABI.h'),
    original_candidate_sha256=sha(candidate),original_audit_sha256=sha(ROOT/'build/display-analysis/mobile-graphics-legacy-abi.json'),
    compiled_object_sha256=sha(obj),late_object_sha256=sha(late),archive_sha256=sha(archive),
    bindings={n:hex(v) for n,v in bindings.items()},virtual_entries=358,owned_entries=owned,inherited_native_entries=native,
    guarded_backend_leaves=[i for i in pure if i not in (213,337)],original_instructions_modified=False,driver_initialized=False,display_presented=False,desktop=False),indent=2)+'\n')
print('Built genuine original Legacy inheritance/dispatch; seven backend leaves still guarded, runtime lifecycle unqualified')
