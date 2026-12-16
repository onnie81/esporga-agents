#!/usr/bin/env python3
# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
"""Esporga agent for Linux: enrols with the server, polls for jobs, runs them with esporga_runner and uploads the
results. Speaks the same /v1 protocol as the Android agent. Python 3.8+, standard library only."""
import glob, hashlib, json, os, platform, shutil, signal, socket, ssl, subprocess, sys, tarfile, threading, time, urllib.error, urllib.request, uuid

VERSION = '0.3.5'
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('ESPORGA_DATA') or os.path.join(os.environ.get('XDG_DATA_HOME') or os.path.expanduser('~/.local/share'), 'esporga')
CONFIG = os.environ.get('ESPORGA_CONFIG') or os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'esporga', 'agent.json')
DEFAULTS = {
    'server': '',
    'runner': os.path.join(HERE, 'esporga_runner'),
    'rom_dirs': ['~/Emulation/roms/n3ds', '~/Emulation/roms/3ds', '/run/media/*/Emulation/roms/n3ds', '/run/media/*/*/Emulation/roms/n3ds',
                 '~/ROMs', '~/roms'],
    'pause_when_gaming': True,
    'require_ac': True,
    'require_process': [],
    'job_start_cmd': [],
    'job_end_cmd': [],
    'api': 'vulkan',
    'cache_gb': 10,
    'max_rss_share': 0.6,
    'rom_store': '',
}
LOCAL = os.path.join(DATA, 'local.json')
ROM_EXT = ('.3ds', '.cci', '.cxi', '.zcci', '.zcxi')


def log(*a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), *a, file=sys.stderr, flush=True)


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default



def proc_rss(pid):
    try:
        with open(f'/proc/{pid}/status') as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def mem_total():
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                if line.startswith('MemTotal:'):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 1 << 40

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
        h = {'User-Agent': f'esporga-agent-linux/{VERSION}'}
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

    def download(self, sha, dest, progress=None):
        if os.path.exists(dest) and sha256(dest) == sha:
            return dest
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part = dest + '.part'
        for attempt in range(1, 6):
            try:
                have = os.path.getsize(part) if os.path.exists(part) else 0
                with self.request(f'/v1/blob/{sha}', headers={'Range': f'bytes={have}-'} if have else None, timeout=300) as r:
                    with open(part, 'ab' if r.status == 206 else 'wb') as f:
                        total = have if r.status == 206 else 0
                        for b in iter(lambda: r.read(1 << 20), b''):
                            f.write(b)
                            total += len(b)
                            if progress:
                                progress(total)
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


class Telemetry:
    def __init__(self):
        self.zones = []
        for z in sorted(glob.glob('/sys/class/thermal/thermal_zone*')):
            t = read(z + '/type')
            if t and read(z + '/temp') is not None:
                self.zones.append((t, z + '/temp'))
        self.hwmon = []
        for h in sorted(glob.glob('/sys/class/hwmon/hwmon*')):
            name = read(h + '/name', '')
            for t in sorted(glob.glob(h + '/temp*_input')):
                label = read(t.replace('_input', '_label'), os.path.basename(t).split('_')[0])
                self.hwmon.append((f'{name}_{label}'.replace(' ', '_'), t))
        self.cpus = sorted(glob.glob('/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq'),
                           key=lambda p: int(p.split('/cpu')[2].split('/')[0]))
        cards = [d for d in sorted(glob.glob('/sys/class/drm/card[0-9]/device')) if os.path.exists(d + '/gpu_busy_percent')]
        self.gpu = cards[0] if cards else None
        self.gpu_freq = next(iter(glob.glob(self.gpu + '/hwmon/hwmon*/freq1_input')), None) if self.gpu else None
        bats = [b for b in sorted(glob.glob('/sys/class/power_supply/*')) if read(b + '/type') == 'Battery']
        self.bat = bats[0] if bats else None

    def temps(self):
        out = {}
        for name, path in self.zones + self.hwmon:
            v = read(path)
            if v and v.lstrip('-').isdigit():
                out[name] = int(v) / 1000
        return out

    def soc_temp(self):
        t = self.temps()
        hot = [v for k, v in t.items() if any(s in k.lower() for s in ('cpu', 'soc', 'tctl', 'k10temp', 'package', 'x86_pkg', 'edge', 'apu'))]
        return max(hot or list(t.values()) or [0.0])

    def battery(self):
        if not self.bat:
            return None, None, None
        pct = read(self.bat + '/capacity')
        status = read(self.bat + '/status', '')
        temp = read(self.bat + '/temp')
        return (int(pct) if pct and pct.isdigit() else None), status in ('Charging', 'Full', 'Not charging'), (int(temp) / 10 if temp and temp.lstrip('-').isdigit() else None)

    def gpu_now(self):
        busy = read(self.gpu + '/gpu_busy_percent') if self.gpu else None
        freq = read(self.gpu_freq) if self.gpu_freq else None
        return (int(freq) if freq and freq.isdigit() else ''), (int(busy) if busy and busy.isdigit() else '')

    def csv_header(self):
        return ','.join(['ms', 'soc_c', 'battery_c', 'thermal_status', 'headroom', 'screen_on', 'gpu_freq', 'gpu_busy'] +
                        [f'cpu{i}_khz' for i in range(len(self.cpus))] + [f'z_{n}' for n, _ in self.zones + self.hwmon])

    def csv_line(self, t0):
        gf, gb = self.gpu_now()
        _, _, bt = self.battery()
        t = self.temps()
        cols = [str(int((time.time() - t0) * 1000)), '%.1f' % self.soc_temp(), '' if bt is None else '%.1f' % bt, '0', 'NaN', '1', str(gf), str(gb)]
        cols += [read(p, '') for p in self.cpus]
        cols += ['%.1f' % t[n] if n in t else '' for n, _ in self.zones + self.hwmon]
        return ','.join(cols)

    def snapshot(self):
        pct, charging, bt = self.battery()
        return {'soc_c': round(self.soc_temp(), 1), 'battery_c': bt, 'battery_pct': pct, 'charging': charging,
                'thermal_status': 0, 'headroom': None, 'screen_on': True}


GL_INFO = {}


def env_file(path):
    out = {}
    for line in (read(path, '') or '').splitlines():
        k, _, v = line.partition('=')
        if k and v:
            out[k.strip()] = v.strip().strip('"')
    return out


def device_info():
    dmi = lambda f: read('/sys/class/dmi/id/' + f, '')
    spruce = env_file('/tmp/spruce_device_info.env')
    product = spruce.get('DEVICE_NAME') or dmi('product_name') or (read('/proc/device-tree/model', '') or '').rstrip('\x00') or socket.gethostname()
    product = {'Jupiter': 'Steam Deck LCD', 'Galileo': 'Steam Deck OLED'}.get(product, product)
    cpu = next((l.split(':', 1)[1].strip() for l in (read('/proc/cpuinfo', '') or '').splitlines() if l.startswith('model name')), platform.processor())
    gpus = []
    for d in sorted(glob.glob('/sys/class/drm/card[0-9]/device')):
        ue = dict(l.split('=', 1) for l in (read(d + '/uevent', '') or '').splitlines() if '=' in l)
        if ue.get('DRIVER'):
            gpus.append(f"{ue['DRIVER']} {ue.get('PCI_ID', '')}".strip())
    if GL_INFO.get('renderer'):
        gpus = [f"{GL_INFO['renderer']} · {GL_INFO.get('version', '')}".strip(' ·')]
    osr = env_file('/etc/os-release')
    build = f"spruce {spruce['CFW_VERSION']}" if spruce.get('CFW_VERSION') else osr.get('PRETTY_NAME', 'Linux')
    return {'model': product, 'manufacturer': dmi('sys_vendor'),
            'soc': cpu or (read('/proc/device-tree/compatible', '') or '').split('\x00')[-1], 'gpu': ' · '.join(gpus), 'os': 'linux',
            'android': '', 'sdk': 0, 'build': f"{build} · {platform.release()}", 'agent': VERSION, 'abi': platform.machine(),
            **({'gl_extensions': GL_INFO['extensions']} if GL_INFO.get('extensions') else {})}


def gl_info(runner):
    try:
        out = subprocess.run([runner, '--gl-info'], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': repr(e)}
    return dict(l.split('=', 1) for l in out.splitlines() if '=' in l)


def process_running(names):
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        comm = read(f'/proc/{pid}/comm', '') or ''
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                cmd = f.read().decode(errors='replace')
        except OSError:
            continue
        if any(n == comm or n in cmd for n in names):
            return True
    return False


def game_running():
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            with open(f'/proc/{pid}/cmdline', 'rb') as f:
                argv = f.read().split(b'\0')
        except OSError:
            continue
        if b'SteamLaunch' in argv and any(a.startswith(b'AppId=') for a in argv):
            return True
    return False


def on_ac():
    mains, bats = [], []
    for d in glob.glob('/sys/class/power_supply/*'):
        t = read(d + '/type', '')
        if t in ('Mains', 'USB', 'USB_C', 'USB_PD'):
            mains.append(read(d + '/online', '0') == '1')
        elif t == 'Battery' and read(d + '/scope', 'System') != 'Device':
            bats.append(read(d + '/status', ''))
    if not bats:
        return True
    if mains:
        return any(mains)
    return any(b != 'Discharging' for b in bats)


class Roms:
    def __init__(self, dirs, index_path):
        self.patterns = [os.path.expanduser(d) for d in dirs]
        self.index_path = index_path
        self.index = load_json(index_path, {})

    def files(self):
        out = []
        for root in sorted({r for pat in self.patterns for r in glob.glob(pat)}):
            for dp, dns, fns in os.walk(root, followlinks=True):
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


class Agent:
    def __init__(self):
        self.cfg = dict(DEFAULTS, **load_json(CONFIG, {}))
        self.cfg.update(load_json(LOCAL, {}))
        self.cfg['runner'] = os.path.join(HERE, os.path.expanduser(self.cfg['runner']))
        self.cfg['rom_dirs'] = [os.path.join(HERE, os.path.expanduser(d)) for d in self.cfg['rom_dirs']]
        self.cfg['server'] = os.environ.get('ESPORGA_SERVER') or self.cfg['server']
        self.rom_store = os.path.expanduser(self.cfg['rom_store']) if self.cfg['rom_store'] else ''
        if self.rom_store:
            self.cfg['rom_dirs'].append(self.rom_store)
            self.gather_roms()
        self.state_path = os.path.join(DATA, 'state.json')
        self.state = load_json(self.state_path, {})
        self.api = Api(self.cfg['server'], lambda: self.state.get('token'))
        self.tel = Telemetry()
        self.roms = Roms(self.cfg['rom_dirs'], os.path.join(DATA, 'romindex.json'))
        self.idle = []
        self.game_seen = 0
        self.stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        signal.signal(signal.SIGINT, lambda *_: self.stop.set())
        self.status = {'state': 'Starting', 'job': '', 'games': '?'}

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

    def gather_roms(self):
        old = os.path.join(DATA, 'blobs', 'roms')
        if not os.path.isdir(old):
            return
        os.makedirs(self.rom_store, exist_ok=True)
        for dp, _, fns in os.walk(old):
            for f in fns:
                dest = os.path.join(self.rom_store, f)
                if os.path.exists(dest):
                    dest = os.path.join(self.rom_store, os.path.basename(dp)[:12] + '-' + f)
                try:
                    shutil.move(os.path.join(dp, f), dest)
                    log('rom moved to', dest)
                except OSError as e:
                    log('rom move', f, repr(e))
        shutil.rmtree(old, ignore_errors=True)

    def rom_fetch(self, rs):
        if rs.get('download') is False or not rs.get('sha256'):
            raise NoRom(f"{rs['name']}: not on the device, and the server does not send it")
        if not self.rom_store:
            raise RuntimeError('no ROM folder chosen: run the installer again')
        os.makedirs(self.rom_store, exist_ok=True)
        dest = os.path.join(self.rom_store, rs['name'])
        if os.path.exists(dest) and os.path.getsize(dest) != rs['size']:
            dest = os.path.join(self.rom_store, rs['sha256'][:12] + '-' + rs['name'])
        need = rs['size'] - (os.path.getsize(dest + '.part') if os.path.exists(dest + '.part') else 0)
        if shutil.disk_usage(self.rom_store).free < need + 2**29:
            raise RuntimeError(f'ROM folder {self.rom_store}: not enough free space for {rs["name"]}')
        self.set_state('Downloading')
        try:
            return self.api.download(rs['sha256'], dest)
        except Refused:
            raise NoRom(f"{rs['name']}: not on the device, and the server does not send it to this device") from None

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
            os.remove(path)
            total -= size

    def hold(self):
        if self.stop.is_set():
            return 'Stopping'
        if self.cfg['require_process'] and not process_running(self.cfg['require_process']):
            return 'Paused: not in the menu'
        if self.cfg['require_ac'] and not on_ac():
            return 'Paused: on battery'
        if self.cfg['pause_when_gaming'] and game_running():
            self.game_seen = time.time()
            return 'Paused: game running'
        if time.time() - self.game_seen < 120:
            return 'Paused: game running'
        return None

    def hook(self, key):
        if self.cfg[key]:
            try:
                subprocess.run(self.cfg[key], timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as e:
                log(key, repr(e))

    def set_state(self, state):
        self.status['state'] = state
        self.write_status()

    def write_status(self):
        save_json(os.path.join(DATA, 'status.json'),
                  dict(self.status, name=self.state.get('name', ''), enrolled=bool(self.state.get('token')), version=VERSION,
                       rom_folder=self.rom_store, t=int(time.time())))

    def cooldown(self, spec):
        spec = spec or {}
        target, max_s, t0 = self.baseline() + spec.get('delta_c', 2.0), spec.get('max_s', 300), time.time()
        while self.tel.soc_temp() > target and time.time() - t0 < max_s and not self.stop.wait(1):
            pass
        return time.time() - t0

    def run(self, spec):
        job_id = spec['id']
        self.status['job'] = f"{spec.get('batch')} #{spec.get('seq')} {spec.get('label')} {spec.get('game')}"
        job_dir = os.path.join(DATA, 'jobs', str(job_id))
        shutil.rmtree(job_dir, ignore_errors=True)
        out, home = os.path.join(job_dir, 'out'), os.path.join(job_dir, 'home')
        for d in (out, os.path.join(home, 'system'), os.path.join(home, 'saves', 'Azahar', 'cheats')):
            os.makedirs(d, exist_ok=True)
        info = {'spec': spec, 'device': device_info(), 'baseline_c': self.baseline()}
        status, exit_code, interrupted, moved_cache, hooked = 'failed', -1, None, None, False
        try:
            core = self.blob(spec['core']['sha256'], spec['core']['sha256'] + '.so')
            state = self.blob(spec['state']['sha256'], spec['state']['sha256'] + '.state')
            saves = self.blob(spec['saves']['sha256'], spec['saves']['sha256'] + '.tar')
            with tarfile.open(saves) as t:
                try:
                    t.extractall(os.path.join(home, 'saves', 'Azahar'), filter='data')
                except TypeError:
                    t.extractall(os.path.join(home, 'saves', 'Azahar'))
            rs = spec['rom']
            rom = self.roms.find(rs['sha256'], rs['size']) if rs.get('sha256') else None
            info['rom_source'] = 'device (sha256)' if rom else 'sent'
            rom = rom or self.rom_fetch(rs)
            info['rom_path'] = rom
            drv = spec.get('driver', {}).get('name', 'stock')
            if drv != 'stock':
                raise RuntimeError(f'driver {drv}: the Linux agent runs the system Vulkan driver only')
            info['driver_source'] = 'system'
            warm = spec.get('shader_cache', 'warm') == 'warm'
            cache = os.path.join(DATA, 'shadercache', spec['core']['sha256'][:16] + '-system') if warm else os.path.join(job_dir, 'shadercache')
            az, mesa, nv = (os.path.join(cache, d) for d in ('azahar', 'mesa', 'nvidia'))
            for d in (az, mesa, nv):
                os.makedirs(d, exist_ok=True)
            info['shader_cache'] = 'warm' if warm and any(fs for _, _, fs in os.walk(az)) else 'cold'
            link = os.path.join(home, 'saves', 'Azahar', 'shaders')
            if os.path.islink(link) or os.path.isfile(link):
                os.remove(link)
            elif os.path.isdir(link):
                shutil.rmtree(link)
            try:
                os.symlink(az, link)
            except OSError:
                os.rename(az, link)
                moved_cache = (link, az)

            self.set_state('Cooling')
            info['start_c'] = self.tel.soc_temp()
            info['cooldown_s'] = self.cooldown(spec.get('cooldown'))
            info['run_start_c'] = self.tel.soc_temp()

            cmd = [self.cfg['runner'], '--core', core, '--rom', rom, '--system', os.path.join(home, 'system'),
                   '--saves', os.path.join(home, 'saves'), '--frames', str(spec['frames']), '--frame-log', os.path.join(out, 'frames.log')]
            cmd += ['--api', spec.get('api') or self.cfg['api']]
            for k, v in (spec.get('options') or {}).items():
                cmd += ['--option', f'{k}={v}']
            for s in spec.get('shots') or []:
                cmd += ['--shot', f"{s}:{os.path.join(out, f'shot_{s}.png')}"]
            env = dict(os.environ)
            env.update({k: str(v) for k, v in (spec.get('env') or {}).items()})
            env.update({'AZAHAR_RELOAD': f"{spec.get('load_at', 30)}:{state}", 'AZAHAR_PERF_LOG': os.path.join(out, 'perf.log'),
                        'AZAHAR_STALL_LOG': os.path.join(out, 'stall.log'), 'HOME': home, 'TMPDIR': job_dir,
                        'MESA_SHADER_CACHE_DIR': mesa, '__GL_SHADER_DISK_CACHE_PATH': nv})

            self.set_state('Running')
            self.hook('job_start_cmd')
            hooked = True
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
                p = subprocess.Popen(cmd, cwd=job_dir, env=env, stdout=rl, stderr=subprocess.STDOUT)
                deadline, timed_out, exit_code = t0 + spec.get('timeout_s', 900), False, None
                max_rss = self.cfg['max_rss_share'] * mem_total()
                asleep = lambda: time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
                slept0 = asleep()
                while exit_code is None:
                    try:
                        exit_code = p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        why = ('Suspended' if asleep() - slept0 > 2 else 'timeout' if time.time() > deadline
                               else 'memory' if proc_rss(p.pid) > max_rss else self.hold())
                        if why:
                            rss_at = proc_rss(p.pid)
                            p.kill()
                            p.wait()
                            exit_code, timed_out = -2, why == 'timeout'
                            if why == 'memory':
                                exit_code, info['memory_mb'] = -3, rss_at >> 20
                            elif not timed_out:
                                interrupted = why
            stop.set()
            sampler.join()
            exit_code = exit_code if exit_code >= 0 or exit_code in (-2, -3) else 128 - exit_code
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
            if moved_cache:
                os.rename(*moved_cache)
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
        shutil.rmtree(job_dir, ignore_errors=True)
        self.prune()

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
        shutil.rmtree(os.path.join(DATA, 'jobs'), ignore_errors=True)
        if self.cfg['api'] == 'gles':
            GL_INFO.update(gl_info(self.cfg['runner']))
            log('gl', GL_INFO.get('renderer') or GL_INFO.get('error') or 'none', GL_INFO.get('version', ''))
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
                    self.stop.wait(10)
                    continue
                self.record_idle()
                if time.time() - last_tel > 30:
                    snap = self.tel.snapshot()
                    snap.update(baseline_c=self.baseline(), games=self.status['games'], drivers=[], device=device_info(),
                                state=self.status['state'], job=self.status['job'])
                    if self.rom_store and os.path.isdir(self.rom_store):
                        snap.update(rom_folder=self.rom_store, rom_free_gb=round(shutil.disk_usage(self.rom_store).free / 2**30, 1))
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
                self.stop.wait(10)
            except Unauthorized:
                log('token rejected, enrolling again')
                self.state = {'device_id': str(uuid.uuid4())}
                self.save()
            except Exception as e:
                self.status['state'] = 'Offline'
                self.write_status()
                log('offline:', repr(e))
                self.stop.wait(30)


if __name__ == '__main__':
    if sys.argv[1:] == ['status']:
        st = load_json(os.path.join(DATA, 'status.json'), {})
        age = int(time.time()) - st.get('t', 0)
        print(st.get('name') or '(not enrolled)', '·', st.get('state', 'not running'), *(['· code', st['code']] if st.get('code') else []),
              *(['·', st['job']] if st.get('job') else []), '· agent', st.get('version', '?'), *(['· stale', f'{age}s'] if age > 60 else []))
    else:
        Agent().loop()
