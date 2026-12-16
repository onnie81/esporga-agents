# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
"""The Linux agent against a real esporga-server on a free local port, with a stand-in runner: a ROM the device has
under another name, a ROM the server sends into the ROM folder, and a ROM the server does not send to the device.
ESPORGA_SERVER_DIR is the esporga-server checkout (by default the one beside this repo)."""
import hashlib, importlib.util, json, os, socket, sqlite3, subprocess, sys, tempfile, textwrap, time, unittest, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT = os.path.join(HERE, '..', 'desktop', 'linux', 'esporga_agent.py')
SERVER_DIR = os.environ.get('ESPORGA_SERVER_DIR') or next(
    (d for d in (os.path.join(HERE, '..', '..', n) for n in ('server', 'esporga-server')) if os.path.isfile(os.path.join(d, 'esporga.py'))), '')
SERVER = os.path.join(SERVER_DIR, 'esporga.py')

RUNNER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import sys
    a = sys.argv
    frames = int(a[a.index('--frames') + 1]) if '--frames' in a else 1
    with open(a[a.index('--frame-log') + 1], 'w') as f:
        for i in range(1, frames + 1):
            f.write(f'{i} 5000\\n')
''')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def read(path):
    with open(path) as f:
        return f.read()


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


@unittest.skipUnless(os.path.isfile(SERVER), 'no esporga-server checkout: set ESPORGA_SERVER_DIR')
class LinuxAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.rom = os.urandom(4096)
        write(f'{t}/goldens/demo/manifest.json', json.dumps({
            'title': 'Demo', 'rom': 'demo/demo.3ds', 'states': [{'frame': 600, 'state': 'states/600.state'}]}).encode())
        write(f'{t}/goldens/demo/states/600.state', b'state')
        write(f'{t}/goldens/demo/states/saves/sdmc/save.bin', b'save')
        write(f'{t}/cores/demo/azahar_libretro.so', b'core')
        write(f'{t}/server-roms/demo/demo.3ds', self.rom)
        write(f'{t}/runner', RUNNER.encode())
        os.chmod(f'{t}/runner', 0o755)
        port = free_port()
        self.url = f'http://127.0.0.1:{port}'
        self.env = dict(os.environ, ESPORGA_HOME=f'{t}/data', ESPORGA_GOLDENS=f'{t}/goldens', ESPORGA_CORES=f'{t}/cores',
                        ESPORGA_ROMS=f'{t}/server-roms')
        self.server = subprocess.Popen([sys.executable, SERVER, 'serve', '--port', str(port)], env=self.env, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + '/v1/ping', timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        self.agent = self.agent_log = None

    def tearDown(self):
        if self.agent:
            self.agent.terminate()
            self.agent.wait(30)
            self.agent_log.close()
        self.server.terminate()
        self.server.wait()
        self.tmp.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, SERVER, *args], env=self.env, check=True, capture_output=True, text=True).stdout

    def log(self):
        return read(f'{self.tmp.name}/agent.log')

    def start_agent(self, rom_dirs, send_roms):
        t = self.tmp.name
        write(f'{t}/agent.json', json.dumps({
            'server': self.url, 'runner': f'{t}/runner', 'rom_dirs': rom_dirs, 'rom_store': f'{t}/rom-store',
            'pause_when_gaming': False, 'require_ac': False}).encode())
        env = dict(os.environ, ESPORGA_DATA=f'{t}/agent-data', ESPORGA_CONFIG=f'{t}/agent.json')
        self.agent_log = open(f'{t}/agent.log', 'w')
        self.agent = subprocess.Popen([sys.executable, AGENT], env=env, stderr=self.agent_log)
        status = f'{t}/agent-data/status.json'
        for _ in range(300):
            try:
                code = json.loads(read(status)).get('code')
                if code:
                    self.cli('approve', code, '--name', 'dev1', *(['--send-roms'] if send_roms else []))
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        self.fail('the agent showed no enrollment code: ' + self.log())

    def run_job(self, batch):
        self.cli('submit', '--device', 'dev1', '--game', 'demo', '--state', '600', '--cores', 'demo', '--reps', '1',
                 '--no-warmup', '--frames', '120', '--batch', batch)
        for _ in range(900):
            with sqlite3.connect(f'{self.tmp.name}/data/esporga.db') as c:
                rows = c.execute('select id, state, status from jobs where batch=?', (batch,)).fetchall()
            if rows and rows[0][1] not in ('queued', 'running'):
                return rows[0]
            time.sleep(0.2)
        self.fail('the job did not finish: ' + self.log())

    def job_info(self, jid):
        return json.loads(read(f'{self.tmp.name}/data/results/{jid}/job.json'))

    def test_device_copy_under_another_name(self):
        write(f'{self.tmp.name}/agent-roms/somewhere/renamed.3ds', self.rom)
        self.start_agent([f'{self.tmp.name}/agent-roms'], send_roms=False)
        jid, state, status = self.run_job('a1')
        self.assertEqual((state, status), ('done', 'done'), self.log())
        self.assertEqual(len(read(f'{self.tmp.name}/data/results/{jid}/frames.log').splitlines()), 120)
        info = self.job_info(jid)
        self.assertTrue(info['rom_path'].endswith('renamed.3ds'))
        self.assertTrue(info['rom_source'].startswith('device'))
        self.assertFalse(os.path.exists(f'{self.tmp.name}/rom-store/demo.3ds'))

    def test_server_sends_the_rom_into_the_rom_folder(self):
        self.start_agent([f'{self.tmp.name}/agent-roms'], send_roms=True)
        jid, state, status = self.run_job('a2')
        self.assertEqual((state, status), ('done', 'done'), self.log())
        info = self.job_info(jid)
        self.assertEqual(info['rom_source'], 'sent')
        kept = f'{self.tmp.name}/rom-store/demo.3ds'
        self.assertEqual(info['rom_path'], kept)
        with open(kept, 'rb') as f:
            self.assertEqual(hashlib.sha256(f.read()).digest(), hashlib.sha256(self.rom).digest())
        jid, state, status = self.run_job('a3')
        self.assertEqual((state, status), ('done', 'done'), self.log())
        self.assertTrue(self.job_info(jid)['rom_source'].startswith('device'))

    def test_rom_not_sent_ends_as_no_rom(self):
        self.start_agent([f'{self.tmp.name}/agent-roms'], send_roms=False)
        _, state, status = self.run_job('a4')
        self.assertEqual((state, status), ('failed', 'no-rom'))
        self.assertFalse(os.path.exists(f'{self.tmp.name}/rom-store/demo.3ds'))

    def test_refused_rom_blob_raises_refused(self):
        self.start_agent([f'{self.tmp.name}/agent-roms'], send_roms=False)
        self.run_job('a5')
        token = json.loads(read(f'{self.tmp.name}/agent-data/state.json'))['token']
        spec = importlib.util.spec_from_file_location('esporga_agent', AGENT)
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        api = agent.Api(self.url, lambda: token)
        with self.assertRaises(agent.Refused):
            api.download(hashlib.sha256(self.rom).hexdigest(), f'{self.tmp.name}/x/demo.3ds')


if __name__ == '__main__':
    unittest.main()
