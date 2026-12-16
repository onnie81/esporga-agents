#!/usr/bin/env python3
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
"""Esporga agent for Windows: enrols with the server, polls for jobs, runs them with esporga_runner.exe and uploads the
results. Speaks the same /v1 protocol as the Android and Linux agents. Python 3.8+, standard library only."""
import concurrent.futures as cf, ctypes, ctypes.wintypes as wt, hashlib, json, os, platform, shutil, signal, socket, ssl, stat, subprocess, sys, tarfile, \
    threading, time, urllib.error, urllib.request, uuid, winreg

VERSION = '0.1.3'
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('ESPORGA_DATA') or os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~\\AppData\\Local'), 'esporga')
CONFIG = os.environ.get('ESPORGA_CONFIG') or os.path.join(DATA, 'agent.json')
DEFAULTS = {
    'server': '',
    'runner': os.path.join(HERE, 'esporga_runner.exe'),
    'rom_dirs': ['*:\\Emulation\\roms\\n3ds', '*:\\Emulation\\roms\\3ds', '*:\\RetroBat\\roms\\3ds', '~\\Emulation\\roms\\n3ds',
                 '~\\Emulation\\roms\\3ds', '~\\ROMs', '~\\roms'],
    'pause_when_gaming': True,
    'require_ac': True,
    'require_process': [],
    'job_start_cmd': [],
    'job_end_cmd': [],
    'vk_device': '',
    'keep_awake': True,
    'cache_gb': 10,
    'rom_store': '',
    'min_free_gb': 20,
}
ROM_EXT = ('.3ds', '.cci', '.cxi', '.zcci', '.zcxi')
CREATE_NO_WINDOW = 0x08000000
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_log_lock = threading.Lock()


def log(*a):
    line = ' '.join([time.strftime('%Y-%m-%d %H:%M:%S')] + [str(x) for x in a])
    with _log_lock:
        if sys.stderr:
            print(line, file=sys.stderr, flush=True)
        try:
            path = os.path.join(DATA, 'agent.log')
            if os.path.exists(path) and os.path.getsize(path) > 4 << 20:
                os.replace(path, path + '.1')
            with open(path, 'a', encoding='utf-8') as f:
                f.write(line + '\n')
        except OSError:
            pass


def load_json(path, default):
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def reg(root, key, name, default=None):
    try:
        with winreg.OpenKey(root, key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return default


def is_reparse(path):
    try:
        return bool(os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return False


def rmtree(path):
    """shutil.rmtree that removes junctions and links instead of descending into them (the shader cache is one)."""
    if not os.path.exists(path):
        return
    for dp, dns, _ in os.walk(path):
        for d in list(dns):
            p = os.path.join(dp, d)
            if is_reparse(p):
                try:
                    os.rmdir(p)
                except OSError:
                    os.unlink(p)
                dns.remove(d)
    shutil.rmtree(path, ignore_errors=True)


class Unauthorized(Exception):
    pass


class Refused(Exception):
    """The server will not send this blob to this device (HTTP 403)."""


class NoRom(Exception):
    """The job's ROM is not on the device and the server does not send it."""


class Api:
    def __init__(self, base, token):
        self.base, self.token = base.rstrip('/'), token
        self.ctx = ssl.create_default_context()

    def request(self, path, method='GET', body=None, headers=None, timeout=120):
        h = {'User-Agent': f'esporga-agent-windows/{VERSION}'}
        if self.token():
            h['Authorization'] = 'Bearer ' + self.token()
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=h)
        try:
            return urllib.request.urlopen(req, timeout=timeout, context=self.ctx)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise Unauthorized() from e
            if e.code == 403:
                raise Refused(path) from e
            raise

    def post_json(self, path, obj):
        with self.request(path, 'POST', json.dumps(obj).encode(), {'Content-Type': 'application/json'}) as r:
            data = r.read()
            return json.loads(data) if data else None

    def poll(self):
        with self.request('/v1/poll') as r:
            return None if r.status == 204 else json.loads(r.read())

    def segmented(self, sha, part, size, streams):
        """Downloads a large blob over several ranged requests at once (one stream through the tunnel is slow); each
        segment resumes from what it already has."""
        bounds = [(i * size // streams, (i + 1) * size // streams - 1) for i in range(streams)]
        segs = [f'{part}.{i}' for i in range(streams)]

        def get(i):
            a, b = bounds[i]
            for attempt in range(1, 7):
                have = os.path.getsize(segs[i]) if os.path.exists(segs[i]) else 0
                if a + have > b:
                    break
                try:
                    with self.request(f'/v1/blob/{sha}', headers={'Range': f'bytes={a + have}-{b}'}, timeout=300) as r:
                        if r.status != 206 or not r.headers.get('Content-Range', '').startswith(f'bytes {a + have}-{b}/'):
                            raise RuntimeError('the server does not send byte ranges')
                        with open(segs[i], 'ab') as f:
                            for chunk in iter(lambda: r.read(1 << 20), b''):
                                f.write(chunk)
                except (Unauthorized, Refused, RuntimeError):
                    raise
                except (OSError, urllib.error.URLError) as e:
                    if attempt == 6:
                        raise
                    log('download', sha[:12], 'segment', i, 'retry', attempt, e)
                    time.sleep(3 * attempt)
            if os.path.getsize(segs[i]) != b - a + 1:
                raise OSError(f'segment {i} of {sha[:12]} is {os.path.getsize(segs[i])} bytes, not {b - a + 1}')

        with cf.ThreadPoolExecutor(streams) as ex:
            list(ex.map(get, range(streams)))
        os.replace(segs[0], part)
        with open(part, 'ab') as out:
            for seg in segs[1:]:
                with open(seg, 'rb') as f:
                    shutil.copyfileobj(f, out, 1 << 22)
                os.remove(seg)

    def download(self, sha, dest, size=None, streams=6):
        if os.path.exists(dest) and sha256(dest) == sha:
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part = dest + '.part'
        if size and size >= 64 << 20 and not os.path.exists(part):
            try:
                self.segmented(sha, part, size, streams)
                if sha256(part) == sha:
                    os.replace(part, dest)
                    return dest
                os.remove(part)
                log('download', sha[:12], 'did not verify after the segments, one stream')
            except RuntimeError as e:
                for i in range(streams):
                    if os.path.exists(f'{part}.{i}'):
                        os.remove(f'{part}.{i}')
                log('download', sha[:12], 'one stream:', e)
        for attempt in range(1, 6):
            try:
                have = os.path.getsize(part) if os.path.exists(part) else 0
                with self.request(f'/v1/blob/{sha}', headers={'Range': f'bytes={have}-'} if have else None, timeout=300) as r:
                    with open(part, 'ab' if r.status == 206 else 'wb') as f:
                        for b in iter(lambda: r.read(1 << 20), b''):
                            f.write(b)
                if sha256(part) == sha:
                    os.replace(part, dest)
                    return dest
                os.remove(part)
            except Unauthorized:
                raise
            except (OSError, urllib.error.URLError) as e:
                if attempt == 5:
                    raise
                log('download', sha[:12], 'retry', attempt, e)
                time.sleep(5 * attempt)
        raise OSError(f'blob {sha} did not verify')

    def upload(self, job_id, archive, status, exit_code):
        with open(archive, 'rb') as f:
            body = f.read()
        with self.request(f'/v1/result/{job_id}', 'POST', body, {'Content-Type': 'application/gzip', 'X-Esporga-Status': status,
                                                               'X-Esporga-Exit': str(exit_code)}, timeout=600):
            pass


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte), ('BatteryLifePercent', ctypes.c_ubyte),
                ('SystemStatusFlag', ctypes.c_ubyte), ('BatteryLifeTime', wt.DWORD), ('BatteryFullLifeTime', wt.DWORD)]


def power():
    """(on AC, battery percent or None when there is no battery)."""
    s = SYSTEM_POWER_STATUS()
    if not k32.GetSystemPowerStatus(ctypes.byref(s)):
        return True, None
    no_battery = s.BatteryFlag == 255 or s.BatteryFlag & 128 or s.BatteryLifePercent == 255
    return s.ACLineStatus != 0, None if no_battery else int(s.BatteryLifePercent)


class Adl:
    """AMD GPU sensors through the driver's ADL library (atiadlxx.dll), present wherever the AMD driver is installed."""
    SENSORS = {1: 'gfxclk', 2: 'memclk', 8: 'edge', 9: 'mem', 19: 'gfx_busy', 23: 'asic_w', 27: 'hotspot', 28: 'gfx',
               29: 'soc', 32: 'cpu', 33: 'cpu_w', 34: 'cpuclk', 35: 'throttle', 73: 'board_w'}
    TEMPS = ('cpu', 'soc', 'gfx', 'edge', 'hotspot', 'mem')

    class AdapterInfo(ctypes.Structure):
        _fields_ = [('iSize', ctypes.c_int), ('iAdapterIndex', ctypes.c_int), ('strUDID', ctypes.c_char * 256),
                    ('iBusNumber', ctypes.c_int), ('iDeviceNumber', ctypes.c_int), ('iFunctionNumber', ctypes.c_int),
                    ('iVendorID', ctypes.c_int), ('strAdapterName', ctypes.c_char * 256), ('strDisplayName', ctypes.c_char * 256),
                    ('iPresent', ctypes.c_int), ('iExist', ctypes.c_int), ('strDriverPath', ctypes.c_char * 256),
                    ('strDriverPathExt', ctypes.c_char * 256), ('strPNPString', ctypes.c_char * 256), ('iOSDisplayIndex', ctypes.c_int)]

    class PMLog(ctypes.Structure):
        _fields_ = [('size', ctypes.c_int), ('sensors', (ctypes.c_int * 2) * 256)]

    def __init__(self):
        self.ok, self.name, self.supported = False, '', {}
        try:
            self.lib = ctypes.CDLL('atiadlxx.dll')
        except OSError:
            return
        malloc = ctypes.cdll.msvcrt.malloc
        malloc.restype, malloc.argtypes = ctypes.c_void_p, [ctypes.c_size_t]
        self._malloc = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_int)(lambda n: malloc(max(n, 1)))
        self.ctx = ctypes.c_void_p()
        if self.lib.ADL2_Main_Control_Create(self._malloc, 1, ctypes.byref(self.ctx)) != 0:
            return
        self.query = getattr(self.lib, 'ADL2_New_QueryPMLogData_Get', None)
        n = ctypes.c_int()
        if not self.query or self.lib.ADL2_Adapter_NumberOfAdapters_Get(self.ctx, ctypes.byref(n)) != 0 or n.value <= 0:
            return
        infos = (self.AdapterInfo * n.value)()
        for i in infos:
            i.iSize = ctypes.sizeof(self.AdapterInfo)
        if self.lib.ADL2_Adapter_AdapterInfo_Get(self.ctx, infos, ctypes.sizeof(infos)) != 0:
            return
        seen = set()
        for i in infos:
            key = (i.iBusNumber, i.iDeviceNumber, i.iFunctionNumber)
            if i.iVendorID not in (1002, 0x1002) or key in seen:
                continue
            seen.add(key)
            out = self.PMLog()
            if self.query(self.ctx, i.iAdapterIndex, ctypes.byref(out)) == 0:
                self.index, self.name, self.ok = i.iAdapterIndex, i.strAdapterName.decode(errors='replace'), True
                self.supported = {k: v for k, v in self.SENSORS.items() if out.sensors[k][0]}
                break

    def read(self):
        if not self.ok:
            return {}
        out = self.PMLog()
        if self.query(self.ctx, self.index, ctypes.byref(out)) != 0:
            return {}
        return {name: out.sensors[k][1] for k, name in self.supported.items()}


class PDH_FMT_COUNTERVALUE_ITEM(ctypes.Structure):
    _fields_ = [('szName', ctypes.c_wchar_p), ('CStatus', wt.DWORD), ('pad', wt.DWORD), ('doubleValue', ctypes.c_double)]


class Pdh:
    """Windows performance counters: per-core CPU clock and GPU 3D engine utilization (any vendor)."""

    def __init__(self):
        self.lib = ctypes.WinDLL('pdh')
        self.q = ctypes.c_void_p()
        self.counters = {}
        if self.lib.PdhOpenQueryW(None, None, ctypes.byref(self.q)) != 0:
            self.q = None
            return
        for key, path in (('perf', '\\Processor Information(*)\\% Processor Performance'),
                          ('freq', '\\Processor Information(*)\\Processor Frequency'),
                          ('gpu3d', '\\GPU Engine(*engtype_3D)\\Utilization Percentage')):
            c = ctypes.c_void_p()
            if self.lib.PdhAddEnglishCounterW(self.q, path, None, ctypes.byref(c)) == 0:
                self.counters[key] = c
        self.lib.PdhCollectQueryData(self.q)

    def _array(self, key):
        c = self.counters.get(key)
        if not c:
            return {}
        size, count = wt.DWORD(0), wt.DWORD(0)
        self.lib.PdhGetFormattedCounterArrayW(c, 0x200, ctypes.byref(size), ctypes.byref(count), None)
        if not size.value:
            return {}
        buf = ctypes.create_string_buffer(size.value)
        if self.lib.PdhGetFormattedCounterArrayW(c, 0x200, ctypes.byref(size), ctypes.byref(count), buf) != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM))
        return {items[i].szName: items[i].doubleValue for i in range(count.value) if items[i].CStatus in (0, 1)}

    def sample(self):
        """(per-core kHz in core order, GPU 3D busy %) after collecting a new sample."""
        if not self.q:
            return [], None
        self.lib.PdhCollectQueryData(self.q)
        perf, freq = self._array('perf'), self._array('freq')
        cores = []
        for name, mhz in freq.items():
            if '_Total' in name or ',' not in name:
                continue
            g, _, c = name.partition(',')
            if g.isdigit() and c.isdigit():
                cores.append(((int(g), int(c)), int(mhz * perf.get(name, 100.0) / 100.0 * 1000)))
        gpu = self._array('gpu3d') if 'gpu3d' in self.counters else None
        return [khz for _, khz in sorted(cores)], (min(100.0, sum(gpu.values())) if gpu is not None else None)


class Telemetry:
    def __init__(self):
        self.adl = Adl()
        try:
            self.pdh = Pdh()
        except OSError:
            self.pdh = None
        self.lock = threading.Lock()
        self.cpus, self.gpu_busy = (self.pdh.sample() if self.pdh else ([], None))
        self.ncpu = len(self.cpus)
        self.temps_cols = [n for n in Adl.TEMPS if n in self.adl.supported.values()]
        self.power_cols = [n for n in ('asic_w', 'board_w', 'cpu_w', 'throttle') if n in self.adl.supported.values()]

    def refresh(self):
        with self.lock:
            if self.pdh:
                self.cpus, self.gpu_busy = self.pdh.sample()
            return self.adl.read()

    def soc_temp(self, s=None):
        s = self.adl.read() if s is None else s
        hot = [s[n] for n in ('cpu', 'soc', 'gfx', 'edge') if n in s and s[n] > 0]
        return float(max(hot or [s.get('hotspot', 0) or 0]))

    def csv_header(self):
        return ','.join(['ms', 'soc_c', 'battery_c', 'thermal_status', 'headroom', 'screen_on', 'gpu_freq', 'gpu_busy'] +
                        [f'cpu{i}_khz' for i in range(self.ncpu)] + [f'z_adl_{n}' for n in self.temps_cols] + self.power_cols)

    def csv_line(self, t0):
        s = self.refresh()
        busy = s.get('gfx_busy', self.gpu_busy)
        cols = [str(int((time.time() - t0) * 1000)), '%.1f' % self.soc_temp(s), '', '0', 'NaN', '1',
                str(s['gfxclk'] * 1000000) if s.get('gfxclk') else '', '' if busy is None else str(int(round(busy)))]
        cpus = list(self.cpus) + [''] * (self.ncpu - len(self.cpus))
        cols += [str(c) for c in cpus[:self.ncpu]]
        cols += [str(s[n]) if n in s else '' for n in self.temps_cols + self.power_cols]
        return ','.join(cols)

    def snapshot(self):
        ac, pct = power()
        return {'soc_c': round(self.soc_temp(), 1), 'battery_c': None, 'battery_pct': pct, 'charging': ac if pct is not None else None,
                'thermal_status': 0, 'headroom': None, 'screen_on': True, 'disk_free_gb': round(shutil.disk_usage(DATA).free / 2**30, 1)}

    def rom_folder(self, roms):
        return {'rom_folder': roms.store, 'rom_free_gb': round(roms.free_gb(), 1)}


VK_INFO = {}


def vk_info(runner, device):
    env = dict(os.environ, ESPORGA_VK_DEVICE=device) if device else None
    try:
        out = subprocess.run([runner, '--vk-info'], capture_output=True, text=True, timeout=60, env=env, creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': repr(e)}
    info = dict(l.split('=', 1) for l in out.splitlines() if '=' in l)
    return info if info.get('name') or info.get('error') else {'error': 'no Vulkan device'}


def windows_build():
    cv = 'SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion'
    build = reg(winreg.HKEY_LOCAL_MACHINE, cv, 'CurrentBuild', platform.version())
    ubr = reg(winreg.HKEY_LOCAL_MACHINE, cv, 'UBR')
    name = 'Windows 11' if str(build).isdigit() and int(build) >= 22000 else 'Windows 10'
    disp = reg(winreg.HKEY_LOCAL_MACHINE, cv, 'DisplayVersion', '')
    return f"{name} {disp}".strip() + f" · {build}" + (f".{ubr}" if ubr is not None else '')


def device_info():
    bios = 'HARDWARE\\DESCRIPTION\\System\\BIOS'
    product = reg(winreg.HKEY_LOCAL_MACHINE, bios, 'SystemProductName') or socket.gethostname()
    cpu = reg(winreg.HKEY_LOCAL_MACHINE, 'HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0', 'ProcessorNameString', platform.processor())
    gpu = ''
    if VK_INFO.get('name'):
        drv = VK_INFO.get('driver_info') or VK_INFO.get('driver_version', '')
        gpu = f"{VK_INFO['name']} · {VK_INFO.get('driver_name', '')} {drv}".strip()
    elif VK_INFO.get('error'):
        gpu = 'vulkan: ' + VK_INFO['error']
    return {'model': product, 'manufacturer': reg(winreg.HKEY_LOCAL_MACHINE, bios, 'SystemManufacturer', ''),
            'soc': (cpu or '').strip(), 'gpu': gpu, 'os': 'windows', 'android': '', 'sdk': 0, 'build': windows_build(), 'agent': VERSION,
            'abi': {'AMD64': 'x86_64', 'ARM64': 'aarch64'}.get(platform.machine(), platform.machine()),
            **({'vk': {k: v for k, v in VK_INFO.items() if '.' not in k}} if VK_INFO else {})}


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wt.DWORD), ('cntUsage', wt.DWORD), ('th32ProcessID', wt.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                ('th32ModuleID', wt.DWORD), ('cntThreads', wt.DWORD), ('th32ParentProcessID', wt.DWORD), ('pcPriClassBase', ctypes.c_long),
                ('dwFlags', wt.DWORD), ('szExeFile', ctypes.c_wchar * 260)]


def process_names():
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    if not snap or snap == wt.HANDLE(-1).value:
        return set()
    names, e = set(), PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    ok = k32.Process32FirstW(wt.HANDLE(snap), ctypes.byref(e))
    while ok:
        names.add(e.szExeFile.lower())
        ok = k32.Process32NextW(wt.HANDLE(snap), ctypes.byref(e))
    k32.CloseHandle(wt.HANDLE(snap))
    return names


def process_running(names):
    running = process_names()
    return any(n.lower() in running or n.lower() + '.exe' in running for n in names)


def game_running():
    """A Steam game, or any exclusive or borderless full screen application in the user's session."""
    if reg(winreg.HKEY_CURRENT_USER, 'Software\\Valve\\Steam', 'RunningAppID', 0):
        return 'Paused: game running'
    state = ctypes.c_int(0)
    try:
        if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (2, 3, 4):
            return 'Paused: full screen app'
    except (AttributeError, OSError):
        pass
    return None


def asleep_s():
    """Seconds the machine has spent asleep since boot."""
    t = ctypes.c_ulonglong()
    k32.QueryUnbiasedInterruptTime(ctypes.byref(t))
    k32.GetTickCount64.restype = ctypes.c_ulonglong
    return k32.GetTickCount64() / 1000 - t.value / 1e7


def keep_awake(on):
    k32.SetThreadExecutionState(ctypes.c_uint(0x80000000 | (0x1 if on else 0)))


class KillOnClose:
    """A job object that takes the runner down with the agent if the agent dies."""

    class LIMITS(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64), ('LimitFlags', wt.DWORD),
                    ('MinimumWorkingSetSize', ctypes.c_size_t), ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wt.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', wt.DWORD), ('SchedulingClass', wt.DWORD),
                    ('io', ctypes.c_uint64 * 6), ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                    ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]

    def __init__(self):
        k32.CreateJobObjectW.restype = wt.HANDLE
        self.job = k32.CreateJobObjectW(None, None)
        lim = self.LIMITS()
        lim.LimitFlags = 0x2000
        if self.job and not k32.SetInformationJobObject(wt.HANDLE(self.job), 9, ctypes.byref(lim), ctypes.sizeof(lim)):
            self.job = None

    def add(self, popen):
        if self.job:
            k32.AssignProcessToJobObject(wt.HANDLE(self.job), wt.HANDLE(int(popen._handle)))


class Roms:
    """ROMs found on the machine, and the store the ROMs sent by the server stay in (never pruned)."""

    def __init__(self, dirs, store, index_path):
        self.store = store
        if store:
            os.makedirs(store, exist_ok=True)
        self.patterns = [os.path.expanduser(d) for d in dirs] + ([store] if store else [])
        self.index_path = index_path
        self.index = load_json(index_path, {})
        self.lock = threading.Lock()

    def remember(self, path, sha):
        st = os.stat(path)
        with self.lock:
            self.index[path] = {'size': st.st_size, 'mtime': st.st_mtime, 'sha256': sha}
            save_json(self.index_path, self.index)

    def destination(self, sha, name):
        dest = os.path.join(self.store, name)
        c = self.index.get(dest)
        if os.path.exists(dest) and not (c and c.get('sha256') == sha):
            dest = os.path.join(self.store, sha[:12], name)
        return dest

    def adopt(self, path, sha, name):
        """Moves a ROM that an older agent downloaded elsewhere into the store."""
        dest = self.destination(sha, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(path, dest)
        self.remember(dest, sha)
        return dest

    def gather(self, old):
        """Moves everything from a former ROM folder (finished ROMs and partial downloads) into the store."""
        moved = 0
        for dp, _, fns in list(os.walk(old)):
            for fn in fns:
                src = os.path.join(dp, fn)
                entry = self.index.pop(src, None)
                if entry and fn.lower().endswith(ROM_EXT):
                    self.adopt(src, entry['sha256'], fn)
                else:
                    dest = os.path.join(self.store, os.path.relpath(src, old))
                    if os.path.exists(dest):
                        os.remove(src)
                        continue
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    shutil.move(src, dest)
                moved += 1
        with self.lock:
            save_json(self.index_path, self.index)
        rmtree(old)
        return moved

    def free_gb(self):
        return shutil.disk_usage(self.store).free / 2**30 if self.store else 0.0

    def roots(self):
        mask = k32.GetLogicalDrives()
        drives = [chr(65 + i) for i in range(26) if mask >> i & 1]
        out = []
        for p in self.patterns:
            out += [d + p[1:] for d in drives] if p.startswith('*:') else [p]
        return sorted({r for r in out if os.path.isdir(r)})

    def files(self):
        out = []
        for root in self.roots():
            for dp, dns, fns in os.walk(root):
                dns[:] = [d for d in dns if not d.startswith('.')]
                out += [os.path.join(dp, f) for f in fns if f.lower().endswith(ROM_EXT)]
        return out

    def summary(self):
        f = self.files()
        return f"{len(f)} · " + ' · '.join(sorted({os.path.dirname(p) for p in f})[:3]) if f else '0'

    def find(self, sha, size):
        for p in self.files():
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_size != size:
                continue
            c = self.index.get(p)
            if not c or c.get('size') != st.st_size or c.get('mtime') != st.st_mtime:
                c = {'size': st.st_size, 'mtime': st.st_mtime, 'sha256': sha256(p)}
                self.index[p] = c
                save_json(self.index_path, self.index)
            if c['sha256'] == sha:
                return p
        return None

    def obtain(self, api, rom, min_free_gb):
        """(path, 'device'|'sent') for a ROM spec; a sent ROM is kept in the store."""
        path = self.find(rom['sha256'], rom['size']) if rom.get('sha256') else None
        if path:
            return path, 'device'
        if rom.get('download') is False or not rom.get('sha256'):
            raise NoRom(f"{rom['name']}: not on the device, and the server does not send it")
        if not self.store:
            raise RuntimeError('no ROM folder chosen: run the installer again')
        if self.free_gb() - rom['size'] / 2**30 < min_free_gb:
            raise RuntimeError(f"disk: {self.free_gb():.1f} GiB free on the ROM store, {rom['name']} needs "
                               f"{rom['size'] / 2**30:.1f} GiB and {min_free_gb} GiB stay free")
        dest = self.destination(rom['sha256'], rom['name'])
        try:
            api.download(rom['sha256'], dest, rom['size'])
        except Refused:
            raise NoRom(f"{rom['name']}: not on the device, and the server does not send it to this device") from None
        self.remember(dest, rom['sha256'])
        return dest, 'sent'


class Agent:
    def __init__(self):
        self.cfg = dict(DEFAULTS, **load_json(CONFIG, {}))
        self.cfg['runner'] = os.path.join(HERE, os.path.expanduser(self.cfg['runner']))
        self.state_path = os.path.join(DATA, 'state.json')
        self.state = load_json(self.state_path, {})
        self.cfg['server'] = os.environ.get('ESPORGA_SERVER') or self.cfg['server']
        self.api = Api(self.cfg['server'], lambda: self.state.get('token'))
        self.tel = Telemetry()
        store = os.path.abspath(os.path.expanduser(self.cfg['rom_store'])) if self.cfg['rom_store'] else ''
        self.roms = Roms(self.cfg['rom_dirs'], store, os.path.join(DATA, 'romindex.json'))
        self.idle = []
        self.game_seen = 0
        self.stop = threading.Event()
        self.stop_file = os.path.join(DATA, 'stop.request')
        for sig in (signal.SIGTERM, signal.SIGINT, getattr(signal, 'SIGBREAK', None)):
            if sig:
                signal.signal(sig, lambda *_: self.stop.set())
        self.status = {'state': 'Starting', 'job': '', 'games': '?'}
        self.killer = KillOnClose()

    def save(self):
        save_json(self.state_path, self.state)

    def baseline(self):
        return min((t for _, t in self.idle), default=self.tel.soc_temp())

    def record_idle(self):
        now = time.time()
        self.idle.append((now, self.tel.soc_temp()))
        self.idle = [x for x in self.idle if now - x[0] < 1800]

    def blob(self, sha, name):
        self.set_state('Downloading')
        path = self.api.download(sha, os.path.join(DATA, 'blobs', name))
        os.utime(path)
        return path

    def prune(self):
        files = []
        for dp, _, fns in os.walk(os.path.join(DATA, 'blobs')):
            for f in fns:
                try:
                    st = os.stat(os.path.join(dp, f))
                    files.append((st.st_mtime, st.st_size, os.path.join(dp, f)))
                except OSError:
                    pass
        total, cap = sum(f[1] for f in files), self.cfg['cache_gb'] * 2**30
        for _, size, path in sorted(files):
            if total <= cap:
                break
            try:
                os.remove(path)
                total -= size
            except OSError:
                pass

    def hold(self):
        if os.path.exists(self.stop_file):
            self.stop.set()
        if self.stop.is_set():
            return 'Stopping'
        if self.cfg['require_process'] and not process_running(self.cfg['require_process']):
            return 'Paused: not in the menu'
        if self.cfg['require_ac'] and not power()[0]:
            return 'Paused: on battery'
        if self.cfg['pause_when_gaming']:
            why = game_running()
            if why:
                self.game_seen = time.time()
                return why
            if time.time() - self.game_seen < 120:
                return 'Paused: game running'
        return None

    def hook(self, key):
        if self.cfg[key]:
            try:
                subprocess.run(self.cfg[key], timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
            except (OSError, subprocess.SubprocessError) as e:
                log(key, repr(e))

    def set_state(self, state):
        self.status['state'] = state
        self.write_status()

    def write_status(self):
        save_json(os.path.join(DATA, 'status.json'),
                  dict(self.status, name=self.state.get('name', ''), enrolled=bool(self.state.get('token')), version=VERSION, t=int(time.time())))

    def cooldown(self, spec):
        spec = spec or {}
        target, max_s, t0 = self.baseline() + spec.get('delta_c', 2.0), spec.get('max_s', 300), time.time()
        while self.tel.soc_temp() > target and time.time() - t0 < max_s and not self.stop.wait(1):
            pass
        return time.time() - t0

    def fetch(self, spec):
        """A fetch job: the listed ROMs end up in the ROM store (or are already on the machine)."""
        job_id = spec['id']
        self.status['job'] = f"{spec.get('batch')} #{spec.get('seq')} fetch {spec.get('game', '')}"
        self.set_state('Downloading')
        job_dir = os.path.join(DATA, 'jobs', str(job_id))
        rmtree(job_dir)
        os.makedirs(job_dir)
        info, status = {'spec': spec, 'device': device_info(), 'roms': []}, 'done'
        for rom in spec.get('roms') or []:
            if self.stop.is_set():
                status = 'interrupted'
                break
            t0 = time.time()
            try:
                path, source = self.roms.obtain(self.api, rom, self.cfg['min_free_gb'])
                info['roms'].append({'name': rom['name'], 'sha256': rom['sha256'], 'path': path, 'source': source,
                                     'seconds': round(time.time() - t0, 1)})
            except Unauthorized:
                raise
            except NoRom as e:
                info['roms'].append({'name': rom['name'], 'sha256': rom.get('sha256'), 'error': str(e)})
                status = 'no-rom'
            except Exception as e:
                info['roms'].append({'name': rom['name'], 'sha256': rom.get('sha256'), 'error': repr(e)})
                status = 'failed'
        info['free_gb'] = round(self.roms.free_gb(), 1)
        with open(os.path.join(job_dir, 'job.json'), 'w') as f:
            json.dump(info, f, indent=2)
        archive = os.path.join(job_dir, 'result.tar.gz')
        with tarfile.open(archive, 'w:gz') as t:
            t.add(os.path.join(job_dir, 'job.json'), 'job.json')
        self.set_state('Uploading')
        self.api.upload(job_id, archive, status, 0 if status == 'done' else 1)
        self.status['games'] = self.roms.summary()
        log('fetch', job_id, status, ' · '.join(f"{r['name']} {r.get('source') or r.get('error')}" for r in info['roms']))
        rmtree(job_dir)

    def run(self, spec):
        if spec.get('kind') == 'fetch':
            return self.fetch(spec)
        job_id = spec['id']
        self.status['job'] = f"{spec.get('batch')} #{spec.get('seq')} {spec.get('label')} {spec.get('game')}"
        job_dir = os.path.join(DATA, 'jobs', str(job_id))
        rmtree(job_dir)
        out, home = os.path.join(job_dir, 'out'), os.path.join(job_dir, 'home')
        for d in (out, os.path.join(home, 'system'), os.path.join(home, 'saves', 'Azahar', 'cheats')):
            os.makedirs(d, exist_ok=True)
        info = {'spec': spec, 'device': device_info(), 'baseline_c': self.baseline()}
        status, exit_code, interrupted, moved_cache, link, hooked = 'failed', -1, None, None, None, False
        try:
            core = self.blob(spec['core']['sha256'], spec['core']['sha256'] + '.dll')
            state = self.blob(spec['state']['sha256'], spec['state']['sha256'] + '.state')
            saves = self.blob(spec['saves']['sha256'], spec['saves']['sha256'] + '.tar')
            with tarfile.open(saves) as t:
                try:
                    t.extractall(os.path.join(home, 'saves', 'Azahar'), filter='data')
                except TypeError:
                    t.extractall(os.path.join(home, 'saves', 'Azahar'))
            shutil.copyfile(state, os.path.join(job_dir, 'load.state'))
            self.set_state('Downloading')
            rom, source = self.roms.obtain(self.api, spec['rom'], self.cfg['min_free_gb'])
            info['rom_source'] = 'device (sha256)' if source == 'device' else 'sent'
            info['rom_path'] = rom
            drv = spec.get('driver', {}).get('name', 'stock')
            if drv != 'stock':
                raise RuntimeError(f'driver {drv}: the Windows agent runs the installed Vulkan driver only')
            info['driver_source'] = 'system'
            info['vk'] = VK_INFO
            warm = spec.get('shader_cache', 'warm') == 'warm'
            cache = os.path.join(DATA, 'shadercache', spec['core']['sha256'][:16] + '-system') if warm else os.path.join(job_dir, 'shadercache')
            az = os.path.join(cache, 'azahar')
            os.makedirs(az, exist_ok=True)
            info['shader_cache'] = 'warm' if warm and any(fs for _, _, fs in os.walk(az)) else 'cold'
            info['driver_cache'] = 'system'
            link = os.path.join(home, 'saves', 'Azahar', 'shaders')
            if is_reparse(link):
                os.rmdir(link)
            elif os.path.isdir(link):
                rmtree(link)
            try:
                import _winapi
                _winapi.CreateJunction(az, link)
            except (ImportError, OSError):
                if os.path.isdir(link) and not is_reparse(link):
                    os.rmdir(link)
                os.rename(az, link)
                moved_cache = (link, az)

            self.set_state('Cooling')
            info['start_c'] = self.tel.soc_temp()
            info['cooldown_s'] = self.cooldown(spec.get('cooldown'))
            info['run_start_c'] = self.tel.soc_temp()

            cmd = [self.cfg['runner'], '--core', core, '--rom', rom, '--system', os.path.join(home, 'system'),
                   '--saves', os.path.join(home, 'saves'), '--frames', str(spec['frames']), '--frame-log', os.path.join('out', 'frames.log')]
            for k, v in (spec.get('options') or {}).items():
                cmd += ['--option', f'{k}={v}']
            for s in spec.get('shots') or []:
                cmd += ['--shot', f"{s}:{os.path.join('out', f'shot_{s}.png')}"]
            env = dict(os.environ)
            env.update({k: str(v) for k, v in (spec.get('env') or {}).items()})
            env.update({'AZAHAR_RELOAD': f"{spec.get('load_at', 30)}:load.state", 'AZAHAR_PERF_LOG': os.path.join('out', 'perf.log'),
                        'AZAHAR_STALL_LOG': os.path.join('out', 'stall.log'), 'TEMP': job_dir, 'TMP': job_dir})
            if self.cfg['vk_device']:
                env['ESPORGA_VK_DEVICE'] = str(self.cfg['vk_device'])

            self.set_state('Running')
            self.hook('job_start_cmd')
            hooked = True
            if self.cfg['keep_awake']:
                keep_awake(True)
            log('job', job_id, spec.get('label', ''), spec.get('game', ''), 'rom', info['rom_source'], 'cache', info['shader_cache'])
            t0 = time.time()
            stop = threading.Event()

            def sample():
                with open(os.path.join(out, 'telemetry.csv'), 'w') as f:
                    f.write(self.tel.csv_header() + '\n')
                    while not stop.wait(0.25):
                        f.write(self.tel.csv_line(t0) + '\n')
                    f.write(self.tel.csv_line(t0) + '\n')
            sampler = threading.Thread(target=sample, daemon=True)
            sampler.start()
            with open(os.path.join(out, 'runner.log'), 'w') as rl:
                p = subprocess.Popen(cmd, cwd=job_dir, env=env, stdout=rl, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
                self.killer.add(p)
                deadline, timed_out, exit_code = t0 + spec.get('timeout_s', 900), False, None
                slept0 = asleep_s()
                while exit_code is None:
                    try:
                        exit_code = p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        why = 'Suspended' if asleep_s() - slept0 > 2 else 'timeout' if time.time() > deadline else self.hold()
                        if why:
                            p.kill()
                            p.wait()
                            exit_code, timed_out = -2, why == 'timeout'
                            if not timed_out:
                                interrupted = why
            stop.set()
            sampler.join()
            if exit_code > 0x7fffffff:
                info['exit_ntstatus'] = '0x%08X' % exit_code
                exit_code -= 1 << 32
            info.update(wall_ms=int((time.time() - t0) * 1000), exit=exit_code, timed_out=timed_out, end_c=self.tel.soc_temp())
            status = 'interrupted' if interrupted else 'done' if exit_code == 0 else 'failed'
            if interrupted:
                info['interrupted'] = interrupted
        except Unauthorized:
            raise
        except NoRom as e:
            status = 'no-rom'
            info['error'] = str(e)
            log('job', job_id, 'no-rom', str(e))
        except Exception as e:
            info['error'] = repr(e)
            log('job', job_id, 'error', repr(e))
        finally:
            if self.cfg['keep_awake']:
                keep_awake(False)
            if moved_cache:
                os.rename(*moved_cache)
            elif link and is_reparse(link):
                os.rmdir(link)
            if hooked:
                self.hook('job_end_cmd')
        with open(os.path.join(out, 'job.json'), 'w') as f:
            json.dump(info, f, indent=2)
        self.set_state('Uploading')
        archive = os.path.join(job_dir, 'result.tar.gz')
        with tarfile.open(archive, 'w:gz') as t:
            for n in sorted(os.listdir(out)):
                t.add(os.path.join(out, n), n)
        self.api.upload(job_id, archive, status, exit_code)
        log('job', job_id, status, 'exit', exit_code, interrupted or '', self.status['job'])
        rmtree(job_dir)
        self.prune()

    def wait(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.stop.wait(min(1.0, max(0.0, end - time.time()))):
            if os.path.exists(self.stop_file):
                self.stop.set()

    def loop(self):
        try:
            self._loop()
        finally:
            self.set_state('Stopped')
            log('stopped')

    def _loop(self):
        if not self.cfg['server']:
            log('no server: set "server" in', CONFIG, 'or ESPORGA_SERVER')
            return
        log('esporga agent', VERSION, 'server', self.cfg['server'], 'data', DATA)
        try:
            os.remove(self.stop_file)
        except OSError:
            pass
        rmtree(os.path.join(DATA, 'jobs'))
        if self.roms.store:
            self.set_state('Moving ROMs')
            old = os.path.join(DATA, 'blobs', 'roms')
            for sha in os.listdir(old) if os.path.isdir(old) else []:
                for name in os.listdir(os.path.join(old, sha)):
                    if not name.endswith('.part'):
                        log('rom to the store', self.roms.adopt(os.path.join(old, sha, name), sha, name))
            rmtree(old)
            old = os.path.join(DATA, 'roms')
            if os.path.isdir(old) and os.path.normcase(old) != os.path.normcase(self.roms.store):
                log('moved', self.roms.gather(old), 'files from', old, 'to', self.roms.store)
        log('rom folder', self.roms.store or 'not chosen', f'{self.roms.free_gb():.1f} GiB free' if self.roms.store else '')
        VK_INFO.update(vk_info(self.cfg['runner'], self.cfg['vk_device']))
        log('vulkan', VK_INFO.get('name') or VK_INFO.get('error') or 'none', VK_INFO.get('driver_name', ''), VK_INFO.get('driver_info', ''),
            '· adl', self.tel.adl.name or 'none', ','.join(self.tel.adl.supported.values()))
        threading.Thread(target=lambda: self.status.update(games=self.roms.summary()), daemon=True).start()
        last_tel = 0
        while not self.stop.is_set():
            try:
                if not self.state.get('token'):
                    self.state.setdefault('device_id', str(uuid.uuid4()))
                    self.save()
                    r = self.api.post_json('/v1/enroll', dict(device_info(), device_id=self.state['device_id']))
                    if r.get('token'):
                        self.state.update(token=r['token'], name=r.get('name', ''))
                        self.save()
                        log('approved as', self.state['name'])
                        continue
                    if self.status.get('code') != r.get('code'):
                        log('waiting for approval, code', r.get('code'))
                        self.status['code'] = r.get('code')
                    self.status['state'] = 'Waiting for approval'
                    self.write_status()
                    self.wait(10)
                    continue
                self.record_idle()
                if time.time() - last_tel > 30:
                    snap = dict(self.tel.snapshot(), **self.tel.rom_folder(self.roms))
                    snap.update(baseline_c=self.baseline(), games=self.status['games'], drivers=[], device=device_info(),
                                state=self.status['state'], job=self.status['job'])
                    self.api.post_json('/v1/telemetry', snap)
                    last_tel = time.time()
                self.status.pop('code', None)
                why = self.hold()
                self.status['state'], self.status['job'] = why or 'Idle', ''
                self.write_status()
                job = None if why else self.api.poll()
                if job:
                    self.run(job)
                    continue
                self.wait(10)
            except Unauthorized:
                log('token rejected, enrolling again')
                self.state = {'device_id': str(uuid.uuid4())}
                self.save()
            except Exception as e:
                self.status['state'] = 'Offline'
                self.write_status()
                log('offline:', repr(e))
                self.wait(30)


def single_instance():
    k32.CreateMutexW.restype = wt.HANDLE
    handle = k32.CreateMutexW(None, False, 'Local\\esporga-agent')
    return handle if ctypes.get_last_error() != 183 else None


if __name__ == '__main__':
    if sys.argv[1:] == ['status']:
        st = load_json(os.path.join(DATA, 'status.json'), {})
        age = int(time.time()) - st.get('t', 0)
        print(st.get('name') or '(not enrolled)', '·', st.get('state', 'not running'), *(['· code', st['code']] if st.get('code') else []),
              *(['·', st['job']] if st.get('job') else []), '· agent', st.get('version', '?'), *(['· stale', f'{age}s'] if age > 60 else []))
    elif sys.argv[1:] == ['vk-info']:
        print(json.dumps(vk_info(DEFAULTS['runner'], load_json(CONFIG, {}).get('vk_device', '')), indent=1))
    else:
        os.makedirs(DATA, exist_ok=True)
        mutex = single_instance()
        if not mutex:
            log('another agent is running')
            sys.exit(0)
        Agent().loop()
